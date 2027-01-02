package tools

import (
	"context"
	"encoding/json"
	"io"
	"log"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

var (
	speakerTagStripRe = regexp.MustCompile(`(?i)<speaker\b[^>]*>`)
	firstIntRe        = regexp.MustCompile(`\d{1,3}`)
)

type musicDucker struct {
	mu           sync.Mutex
	gen          uint64
	active       bool
	ducked       bool
	preDuckVol   int
	duckedVol    int
	restoreTimer *time.Timer
	watcherGen      uint64
	watcherTimer    *time.Timer
	watcherEmptyASR bool

	// Tunables (overridden only in unit tests).
	duckTargetPct int
	minHold       time.Duration
	maxHold       time.Duration
	ttsLatency    time.Duration
	ttsTail       time.Duration
	charsPerSec   float64
	fadeStepDelay time.Duration
	cancelHold    time.Duration
	shortMaxHold  time.Duration
	watcherPoll   time.Duration
	watcherMaxAge time.Duration
}

func newMusicDucker(duckPct int) *musicDucker {
	if duckPct <= 0 {
		duckPct = 50
	}
	if duckPct > 100 {
		duckPct = 100
	}
	return &musicDucker{
		duckTargetPct: duckPct,
		minHold:       3500 * time.Millisecond,
		maxHold:       45 * time.Second,
		ttsLatency:    2200 * time.Millisecond,
		ttsTail:       1200 * time.Millisecond,
		charsPerSec:   11.5,
		fadeStepDelay: 250 * time.Millisecond,
		cancelHold:    400 * time.Millisecond,
		shortMaxHold:  2200 * time.Millisecond,
		watcherPoll:   180 * time.Millisecond,
		watcherMaxAge: 10 * time.Second,
	}
}

func stripSpeakerTags(text string) string {
	return strings.TrimSpace(speakerTagStripRe.ReplaceAllString(text, ""))
}

func (d *musicDucker) estimateSpeechHold(spokenText string) time.Duration {
	clean := stripSpeakerTags(spokenText)
	runes := len([]rune(clean))
	cps := d.charsPerSec
	if cps <= 0 {
		cps = 11.5
	}
	hold := d.ttsLatency + time.Duration(float64(runes)/cps*float64(time.Second)) + d.ttsTail
	if hold < d.minHold {
		hold = d.minHold
	}
	if hold > d.maxHold {
		hold = d.maxHold
	}
	return hold
}

func (r *Registry) SetQuasarConvLogPath(path string) {
	r.quasarConvLogPath = strings.TrimSpace(path)
}

func (r *Registry) readLatestVolumeFromLogs() int {
	// Check active log first, then rotated backup.
	paths := r.soloistLogPaths
	if len(paths) == 0 {
		return 0
	}
	for i := len(paths) - 1; i >= 0; i-- {
		p := paths[i]
		f, err := os.Open(p)
		if err != nil {
			continue
		}
		if st, err := f.Stat(); err == nil && st.Size() > 128*1024 {
			_, _ = f.Seek(st.Size()-128*1024, io.SeekStart)
		}
		data, err := io.ReadAll(io.LimitReader(f, 128*1024))
		_ = f.Close()
		if err != nil || len(data) == 0 {
			continue
		}
		matches := soloistVolLineRe.FindAllStringSubmatch(string(data), -1)
		for j := len(matches) - 1; j >= 0; j-- {
			if len(matches[j]) == 2 {
				if v, err := strconv.Atoi(matches[j][1]); err == nil && v >= 1 && v <= 100 {
					return v
				}
			}
		}
	}
	return 0
}

func (r *Registry) readCurrentSoloistVolume(ctx context.Context, st *soloistNowState) int {
	if st != nil {
		if st.Volume != nil && *st.Volume >= 1 && *st.Volume <= 100 {
			return *st.Volume
		}
		if st.VolumePercent != nil && *st.VolumePercent >= 1 && *st.VolumePercent <= 100 {
			return *st.VolumePercent
		}
	}
	vctx, cancel := context.WithTimeout(ctx, 1200*time.Millisecond)
	out, err := r.execSoloist(vctx, "volume")
	cancel()
	if err == nil && strings.TrimSpace(out) != "" {
		if m := firstIntRe.FindString(out); m != "" {
			if v, perr := strconv.Atoi(m); perr == nil && v >= 1 && v <= 100 {
				return v
			}
		}
	}
	if v := r.readLatestVolumeFromLogs(); v >= 1 && v <= 100 {
		return v
	}
	return 100
}

func (r *Registry) computeDuckTarget(preVol int) int {
	pct := r.duck.duckTargetPct
	if pct <= 0 || pct >= 100 {
		return preVol
	}
	target := preVol * pct / 100
	floor := 15
	if pct < floor {
		floor = pct
	}
	if target < floor {
		target = floor
	}
	return target
}

func (r *Registry) isVoiceDuckActiveOrDucked() bool {
	if r.duck == nil {
		return false
	}
	r.duck.mu.Lock()
	defer r.duck.mu.Unlock()
	return r.duck.active || r.duck.ducked
}

// BeginVoiceDuck starts lowering Spotify (Soloist) volume asynchronously during a voice turn.
// Returns a generation ID to pass to EndVoiceDuck, or 0 when Spotify ducking is disabled.
func (r *Registry) BeginVoiceDuck(_ context.Context) uint64 {
	if r.duck == nil || !r.cfg.Spotify.Enabled || r.UseYandexMusic() || r.duck.duckTargetPct >= 100 {
		return 0
	}
	d := r.duck
	d.mu.Lock()
	d.gen++
	myGen := d.gen
	if d.restoreTimer != nil {
		d.restoreTimer.Stop()
		d.restoreTimer = nil
	}
	if d.watcherTimer != nil {
		d.watcherTimer.Stop()
		d.watcherTimer = nil
	}
	d.watcherGen = 0
	d.active = true
	alreadyDucked := d.ducked
	d.mu.Unlock()

	if alreadyDucked {
		return myGen
	}

	go func() {
		qctx, qcancel := context.WithTimeout(context.Background(), 1500*time.Millisecond)
		st, _, err := r.querySoloistNow(qctx)
		qcancel()
		if err != nil || st == nil || !strings.EqualFold(st.Status, "playing") {
			return
		}
		preVol := r.readCurrentSoloistVolume(context.Background(), st)
		target := r.computeDuckTarget(preVol)
		if preVol <= 20 || target >= preVol-5 {
			return
		}

		d.mu.Lock()
		if d.gen != myGen || !d.active {
			d.mu.Unlock()
			return
		}
		d.mu.Unlock()

		sctx, scancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
		_, serr := r.execSoloist(sctx, "volume", strconv.Itoa(target))
		scancel()
		if serr != nil {
			return
		}

		var needImmediateRestore bool
		d.mu.Lock()
		if d.gen == myGen && (d.active || d.restoreTimer != nil) {
			d.ducked = true
			d.preDuckVol = preVol
			d.duckedVol = target
			log.Printf("[music] ducked spotify volume %d%% -> %d%% (gen=%d)", preVol, target, myGen)
		} else if !d.ducked {
			needImmediateRestore = true
		}
		d.mu.Unlock()

		if needImmediateRestore {
			rctx, rcancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
			_, _ = r.execSoloist(rctx, "volume", strconv.Itoa(preVol))
			rcancel()
		}
	}()
	return myGen
}

// EndVoiceDuck schedules smooth restoration of Spotify volume after TTS finishes speaking.
func (r *Registry) EndVoiceDuck(gen uint64, spokenText string, canceled bool, shortMusicConfirm bool) {
	if gen == 0 || r.duck == nil {
		return
	}
	d := r.duck
	d.mu.Lock()
	if d.gen != gen {
		d.mu.Unlock()
		return
	}
	d.active = false
	if d.restoreTimer != nil {
		d.restoreTimer.Stop()
		d.restoreTimer = nil
	}
	hold := d.estimateSpeechHold(spokenText)
	if canceled {
		hold = d.cancelHold
	} else if shortMusicConfirm && hold > d.shortMaxHold {
		hold = d.shortMaxHold
	}
	d.restoreTimer = time.AfterFunc(hold, func() {
		r.restoreVoiceDuck(gen)
	})
	d.mu.Unlock()
}

// EndActiveVoiceDuck ends the current duck cycle if one is active or ducked.
func (r *Registry) EndActiveVoiceDuck(spokenText string, canceled bool, shortMusicConfirm bool) {
	if r.duck == nil {
		return
	}
	d := r.duck
	d.mu.Lock()
	if !d.active && !d.ducked {
		d.mu.Unlock()
		return
	}
	gen := d.gen
	d.mu.Unlock()
	r.EndVoiceDuck(gen, spokenText, canceled, shortMusicConfirm)
}

func (r *Registry) restoreVoiceDuck(gen uint64) {
	if r.duck == nil {
		return
	}
	d := r.duck
	d.mu.Lock()
	if (gen != 0 && d.gen != gen) || !d.ducked {
		d.mu.Unlock()
		return
	}
	pre := d.preDuckVol
	cur := d.duckedVol
	d.restoreTimer = nil
	stepDelay := d.fadeStepDelay
	d.mu.Unlock()

	if gen != 0 && pre-cur >= 20 {
		mid := cur + (pre-cur)/2
		mctx, mcancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
		_, _ = r.execSoloist(mctx, "volume", strconv.Itoa(mid))
		mcancel()
		if stepDelay > 0 {
			time.Sleep(stepDelay)
		}
		d.mu.Lock()
		if d.gen != gen {
			// A new voice turn started during fade-in: drop volume back down.
			d.mu.Unlock()
			bctx, bcancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
			_, _ = r.execSoloist(bctx, "volume", strconv.Itoa(cur))
			bcancel()
			return
		}
		d.mu.Unlock()
	}

	rctx, rcancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
	_, err := r.execSoloist(rctx, "volume", strconv.Itoa(pre))
	rcancel()

	d.mu.Lock()
	if gen == 0 || d.gen == gen {
		if err == nil || gen == 0 {
			d.ducked = false
			d.preDuckVol = 0
			d.duckedVol = 0
			log.Printf("[music] restored spotify volume -> %d%%", pre)
		}
	}
	d.mu.Unlock()
}

// RestoreVoiceDuckNow synchronously restores Spotify volume without fading (used on shutdown).
func (r *Registry) RestoreVoiceDuckNow() {
	if r.duck == nil {
		return
	}
	d := r.duck
	d.mu.Lock()
	if d.restoreTimer != nil {
		d.restoreTimer.Stop()
		d.restoreTimer = nil
	}
	if d.watcherTimer != nil {
		d.watcherTimer.Stop()
		d.watcherTimer = nil
	}
	d.active = false
	d.watcherGen = 0
	ducked := d.ducked
	d.mu.Unlock()
	if ducked {
		r.restoreVoiceDuck(0)
	}
}

type quasarConvEvent struct {
	Event string `json:"event"`
	Kind  string `json:"kind"`
	Text  string `json:"text"`
	Route string `json:"route"`
}

// StartQuasarDuckWatcher tails quasar-bridge's conversation log to duck Spotify for native Alice
// replies and to begin ducking early before LLM routing completes.
func (r *Registry) StartQuasarDuckWatcher(ctx context.Context) {
	if r.duck == nil || !r.cfg.Spotify.Enabled || r.UseYandexMusic() || strings.TrimSpace(r.quasarConvLogPath) == "" {
		return
	}
	go func() {
		path := r.quasarConvLogPath
		poll := r.duck.watcherPoll
		if poll <= 0 {
			poll = 180 * time.Millisecond
		}
		var offset int64
		if st, err := os.Stat(path); err == nil {
			offset = st.Size()
		}
		ticker := time.NewTicker(poll)
		defer ticker.Stop()

		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				st, err := os.Stat(path)
				if err != nil {
					offset = 0
					continue
				}
				if st.Size() < offset {
					offset = 0
				}
				if st.Size() == offset {
					continue
				}
				f, err := os.Open(path)
				if err != nil {
					continue
				}
				if offset > 0 {
					if _, err := f.Seek(offset, io.SeekStart); err != nil {
						_ = f.Close()
						continue
					}
				}
				buf, err := io.ReadAll(io.LimitReader(f, 64*1024))
				_ = f.Close()
				if err != nil || len(buf) == 0 {
					continue
				}
				lastNL := strings.LastIndexByte(string(buf), '\n')
				if lastNL < 0 {
					if len(buf) == 64*1024 {
						offset += int64(len(buf))
					}
					continue
				}
				chunk := string(buf[:lastNL])
				offset += int64(lastNL + 1)
				for _, line := range strings.Split(chunk, "\n") {
					line = strings.TrimSpace(line)
					if line == "" {
						continue
					}
					var ev quasarConvEvent
					if json.Unmarshal([]byte(line), &ev) != nil {
						continue
					}
					r.handleQuasarConvEvent(ctx, ev)
				}
			}
		}
	}()
}

func (r *Registry) handleQuasarConvEvent(ctx context.Context, ev quasarConvEvent) {
	d := r.duck
	startWatcherDuck := func() {
		if r.isVoiceDuckActiveOrDucked() {
			return
		}
		g := r.BeginVoiceDuck(ctx)
		if g == 0 {
			return
		}
		d.mu.Lock()
		if d.gen == g {
			d.watcherGen = g
			if d.watcherTimer != nil {
				d.watcherTimer.Stop()
			}
			maxAge := d.watcherMaxAge
			if maxAge <= 0 {
				maxAge = 10 * time.Second
			}
			d.watcherTimer = time.AfterFunc(maxAge, func() {
				d.mu.Lock()
				still := d.watcherGen == g
				if still {
					d.watcherGen = 0
					d.watcherTimer = nil
				}
				d.mu.Unlock()
				if still {
					r.EndVoiceDuck(g, "", true, false)
				}
			})
		}
		d.mu.Unlock()
	}

	switch ev.Event {
	case "request":
		if strings.EqualFold(ev.Kind, "TextInput") && strings.TrimSpace(ev.Text) == "" {
			return
		}
		d.mu.Lock()
		d.watcherEmptyASR = false
		d.mu.Unlock()
		startWatcherDuck()
	case "transcript":
		empty := strings.TrimSpace(ev.Text) == ""
		d.mu.Lock()
		d.watcherEmptyASR = empty
		d.mu.Unlock()
		if empty {
			return
		}
		startWatcherDuck()
	case "route":
		d.mu.Lock()
		emptyASR := d.watcherEmptyASR
		d.watcherEmptyASR = false
		wg := d.watcherGen
		if wg != 0 {
			if d.watcherTimer != nil {
				d.watcherTimer.Stop()
				d.watcherTimer = nil
			}
			d.watcherGen = 0
		}
		d.mu.Unlock()
		if ev.Route == "yandex" && wg != 0 {
			if emptyASR {
				// Empty ASR (silence/false activation): restore music immediately.
				r.EndVoiceDuck(wg, "", true, false)
			} else {
				// Hold duck for ~6s while native Alice answers (timer, alarm, etc.).
				r.EndVoiceDuck(wg, strings.Repeat("а", 45), false, false)
			}
		}
	case "cancel":
		d.mu.Lock()
		d.watcherEmptyASR = false
		if d.watcherTimer != nil {
			d.watcherTimer.Stop()
			d.watcherTimer = nil
		}
		d.watcherGen = 0
		d.mu.Unlock()
		r.EndActiveVoiceDuck("", true, false)
	}
}
