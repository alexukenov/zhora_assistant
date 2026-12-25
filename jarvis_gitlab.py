#!/usr/bin/env python3
"""Strictly read-only GitLab REST API v4 integration (optional module).
Reads host, token, and optional project list from zhora_config (never logged).
"""
import datetime
import http.client
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

import zhora_config as ZC

TZ = ZC.get_tz()

_TLS_LOCAL = threading.local()
_SSL_CTX = ssl.create_default_context()
_CACHE: dict[str, tuple[float, object]] = {}


def _gl_cfg() -> dict:
    return (ZC.load_config().get("gitlab") or {})


def _get_host() -> str:
    raw = str(_gl_cfg().get("host") or "").strip()
    raw = re.sub(r"^https?://", "", raw, flags=re.I)
    return raw.strip("/")


def _get_token() -> str:
    return str(_gl_cfg().get("token") or "").strip()


def _configured_projects() -> list[tuple[int, str, str, list[str]]]:
    """Return configured projects as (id, name, path_with_namespace, aliases), or fetch from API if empty."""
    out = []
    for p in (_gl_cfg().get("projects") or []):
        if not isinstance(p, dict):
            continue
        pid = p.get("id")
        path = str(p.get("path") or p.get("path_with_namespace") or "").strip()
        name = str(p.get("name") or path).strip()
        aliases = [str(a).strip().lower() for a in (p.get("aliases") or [name]) if str(a).strip()]
        if pid and path:
            out.append((int(pid), name, path, aliases))
    if out:
        return out
    try:
        raw = _glab_get("projects?membership=true&simple=true&per_page=20&order_by=last_activity_at", ttl=120.0)
        if isinstance(raw, list):
            for p in raw:
                pid = p.get("id")
                path = str(p.get("path_with_namespace") or "").strip()
                name = str(p.get("name") or path).strip()
                if pid and path:
                    aliases = list({name.lower(), str(p.get("path") or "").lower()})
                    out.append((int(pid), name, path, [a for a in aliases if a]))
    except Exception:
        pass
    return out


def _direct_https_get(endpoint: str, timeout: float = 5.0):
    host = _get_host()
    token = _get_token()
    if not host or not token:
        raise RuntimeError("GitLab не настроен (укажи host и token в настройках)")
    path = "/api/v4/" + endpoint.lstrip("/")
    headers = {"PRIVATE-TOKEN": token, "User-Agent": "StationZhoraGitLab/1.0", "Connection": "keep-alive"}
    for attempt in range(2):
        conn = getattr(_TLS_LOCAL, "conn", None)
        conn_host = getattr(_TLS_LOCAL, "conn_host", None)
        try:
            if conn is None or conn_host != host:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                addr = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
                src_addr = None
                if os.name == "nt" and attempt == 0:
                    lan_ip = ZC.detect_lan_ip("")
                    if lan_ip:
                        src_addr = (lan_ip, 0)
                raw_sock = socket.create_connection((addr, 443), timeout=timeout, source_address=src_addr)
                tls_sock = _SSL_CTX.wrap_socket(raw_sock, server_hostname=host)
                conn = http.client.HTTPSConnection(host, 443, timeout=timeout, context=_SSL_CTX)
                conn.sock = tls_sock
                _TLS_LOCAL.conn = conn
                _TLS_LOCAL.conn_host = host
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status == 200:
                return json.loads(raw.decode("utf-8"))
            raise RuntimeError(f"GitLab HTTP {resp.status}")
        except Exception:
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
            _TLS_LOCAL.conn = None
            _TLS_LOCAL.conn_host = None
            if attempt == 1:
                raise
    return None


def _glab_get(endpoint: str, ttl: float = 25.0, timeout: float = 6.0):
    """Strictly GET call to configured GitLab REST API v4 (read-only)."""
    now = time.monotonic()
    hit = _CACHE.get(endpoint)
    if hit and (now - hit[0]) < ttl:
        return hit[1]
    data = _direct_https_get(endpoint, timeout=min(timeout, 5.0))
    _CACHE[endpoint] = (now, data)
    return data


def _fmt_iso_local(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        tz = ZC.get_tz()
        dt = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(tz)
        now = datetime.datetime.now(tz)
        if dt.date() == now.date():
            return f"сегодня {dt.strftime('%H:%M')}"
        if dt.date() == (now.date() - datetime.timedelta(days=1)):
            return f"вчера {dt.strftime('%H:%M')}"
        return dt.strftime("%d.%m %H:%M")
    except Exception:
        return iso_str[:16]


def resolve_project(query: str, allow_api_search: bool = True) -> tuple[int, str, str] | None:
    """Resolve user-spoken project name to (id, human_name, path_with_namespace)."""
    q = (query or "").strip().lower()
    if not q or q in ("all", "все", "всех", "мои", "основные"):
        return None

    wants_back = bool(re.search(r"бэк|back|сервер|api|апи", q))
    wants_front = bool(re.search(r"фронт|front|сайт|веб|web", q))
    wants_android = bool(re.search(r"андроид|android", q))
    wants_bot = bool(re.search(r"бот|bot", q))

    best = None
    best_score = -1
    for pid, name, path, aliases in _configured_projects():
        score = 0
        for a in aliases:
            if q == a:
                score = max(score, 100 + len(a))
            elif a in q:
                score = max(score, 50 + len(a))
            elif q in a and len(q) >= 4:
                score = max(score, 30 + len(q))
        if score == 0:
            continue
        low_path = path.lower()
        if wants_back and ("back" in low_path):
            score += 40
        elif wants_front and ("front" in low_path or "web" in low_path):
            score += 40
        elif wants_android and ("android" in low_path):
            score += 40
        elif wants_bot and ("bot" in low_path):
            score += 40
        if score > best_score:
            best_score = score
            best = (pid, name, path)

    if best:
        return best

    if not allow_api_search:
        return None

    try:
        enc = urllib.parse.quote(q)
        found = _glab_get(f"projects?membership=true&search={enc}&order_by=last_activity_at&per_page=5", ttl=120.0)
        if isinstance(found, list) and found:
            p = found[0]
            return (p["id"], p.get("name") or p["path"], p["path_with_namespace"])
    except Exception:
        pass
    return None


def _pipeline_jobs_summary(pid: int, pipe_id: int) -> dict:
    try:
        jobs = _glab_get(f"projects/{pid}/pipelines/{pipe_id}/jobs?per_page=30", ttl=15.0)
        by_status = {"running": [], "failed": [], "success": [], "pending": [], "manual": []}
        for j in jobs or []:
            st = j.get("status", "")
            nm = j.get("name", "")
            if st in by_status:
                by_status[st].append(nm)
            elif st in ("created", "waiting_for_resource", "preparing"):
                by_status["pending"].append(nm)
        return {k: v for k, v in by_status.items() if v}
    except Exception as e:
        return {"error": str(e)}


def gitlab_pipelines(project: str = "", limit: int = 5) -> dict:
    """Get latest pipelines (+ job details for running/failed/latest) for one project or all primary projects."""
    resolved = resolve_project(project)
    if resolved is None:
        # Check all 4 primary mobile projects in parallel
        results = {}
        def _check_one(pid):
            _, name, _ = _BY_ID[pid]
            pipes = _glab_get(f"projects/{pid}/pipelines?per_page=3", ttl=20.0) or []
            items = []
            for idx, p in enumerate(pipes):
                entry = {
                    "id": p["id"],
                    "status": p.get("status"),
                    "ref": p.get("ref"),
                    "when": _fmt_iso_local(p.get("created_at", "")),
                }
                if p.get("status") in ("running", "failed", "pending") or idx == 0:
                    entry["jobs"] = _pipeline_jobs_summary(pid, p["id"])
                items.append(entry)
            return name, items

        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(_check_one, pid) for pid in PRIMARY_MOBILE_IDS]
            for f in as_completed(futs):
                try:
                    name, items = f.result()
                    results[name] = items
                except Exception as e:
                    results["error"] = str(e)
        return {"scope": "основные мобильные проекты", "projects": results}

    pid, name, path = resolved
    try:
        pipes = _glab_get(f"projects/{pid}/pipelines?per_page={max(1, min(int(limit), 10))}", ttl=15.0) or []
        out = []
        # Fetch jobs in parallel for latest + any running/failed
        need_jobs = [p["id"] for i, p in enumerate(pipes) if i == 0 or p.get("status") in ("running", "failed")]
        jobs_map = {}
        if need_jobs:
            with ThreadPoolExecutor(max_workers=4) as ex:
                fmap = {ex.submit(_pipeline_jobs_summary, pid, pipe_id): pipe_id for pipe_id in need_jobs[:3]}
                for f in as_completed(fmap):
                    jobs_map[fmap[f]] = f.result()
        for p in pipes:
            entry = {
                "id": p["id"],
                "status": p.get("status"),
                "ref": p.get("ref"),
                "when": _fmt_iso_local(p.get("created_at", "")),
            }
            if p["id"] in jobs_map:
                entry["jobs"] = jobs_map[p["id"]]
            out.append(entry)
        return {"project": name, "path": path, "pipelines": out}
    except Exception as e:
        return {"error": f"Ошибка GitLab pipelines для {name}: {e}"}


def gitlab_merge_requests(project: str = "", state: str = "opened", limit: int = 8) -> dict:
    """List opened or merged merge requests for a project or across user's projects."""
    st = state if state in ("opened", "merged", "closed", "all") else "opened"
    lim = max(1, min(int(limit), 15))
    resolved = resolve_project(project)
    try:
        if resolved is None:
            # Global user MRs (authored + assigned + reviewer)
            with ThreadPoolExecutor(max_workers=2) as ex:
                f1 = ex.submit(_glab_get, f"merge_requests?scope=created_by_me&state={st}&order_by=updated_at&per_page={lim}", 30.0)
                f2 = ex.submit(_glab_get, f"merge_requests?scope=assigned_to_me&state={st}&order_by=updated_at&per_page={lim}", 30.0)
                seen = {}
                for m in (f1.result() or []) + (f2.result() or []):
                    seen[m["id"]] = m
            mrs = sorted(seen.values(), key=lambda x: x.get("updated_at", ""), reverse=True)[:lim]
            proj_label = "мои проекты"
        else:
            pid, proj_label, _ = resolved
            mrs = _glab_get(f"projects/{pid}/merge_requests?state={st}&order_by=updated_at&per_page={lim}", ttl=30.0) or []

        return {
            "project": proj_label,
            "state": st,
            "count": len(mrs),
            "merge_requests": [
                {
                    "iid": m.get("iid"),
                    "title": m.get("title", ""),
                    "author": (m.get("author") or {}).get("name", ""),
                    "branches": f"{m.get('source_branch','')} -> {m.get('target_branch','')}",
                    "draft": bool(m.get("draft") or m.get("work_in_progress")),
                    "updated": _fmt_iso_local(m.get("merged_at") or m.get("updated_at") or ""),
                    "description_snippet": re.sub(r"\s+", " ", (m.get("description") or ""))[:140],
                }
                for m in mrs
            ],
        }
    except Exception as e:
        return {"error": f"Ошибка GitLab MR: {e}"}


def gitlab_project_overview(project: str = "") -> dict:
    """Rich overview of a project's latest functionality: merged MRs, recent commits, tags, latest pipeline, open MRs."""
    resolved = resolve_project(project)
    if not resolved:
        return {"error": f"Проект '{project}' не найден в GitLab"}
    pid, name, path = resolved
    try:
        with ThreadPoolExecutor(max_workers=5) as ex:
            f_pipes = ex.submit(_glab_get, f"projects/{pid}/pipelines?per_page=3", 20.0)
            f_merged = ex.submit(_glab_get, f"projects/{pid}/merge_requests?state=merged&order_by=updated_at&per_page=6", 45.0)
            f_opened = ex.submit(_glab_get, f"projects/{pid}/merge_requests?state=opened&order_by=updated_at&per_page=5", 30.0)
            f_commits = ex.submit(_glab_get, f"projects/{pid}/repository/commits?per_page=6", 30.0)
            f_tags = ex.submit(_glab_get, f"projects/{pid}/repository/tags?per_page=3", 60.0)

            pipes = f_pipes.result() or []
            merged = f_merged.result() or []
            opened = f_opened.result() or []
            commits = f_commits.result() or []
            tags = f_tags.result() or []

        latest_pipe = None
        if pipes:
            p0 = pipes[0]
            latest_pipe = {
                "id": p0["id"],
                "status": p0.get("status"),
                "ref": p0.get("ref"),
                "when": _fmt_iso_local(p0.get("created_at", "")),
            }
            if p0.get("status") in ("running", "failed", "pending"):
                latest_pipe["jobs"] = _pipeline_jobs_summary(pid, p0["id"])

        return {
            "project": name,
            "path": path,
            "latest_tags": [t.get("name") for t in tags],
            "latest_pipeline": latest_pipe,
            "open_mrs": [
                {"iid": m["iid"], "title": m["title"], "author": (m.get("author") or {}).get("name", "")}
                for m in opened
            ],
            "recently_merged_features": [
                {
                    "iid": m["iid"],
                    "title": m["title"],
                    "author": (m.get("author") or {}).get("name", ""),
                    "merged": _fmt_iso_local(m.get("merged_at") or m.get("updated_at") or ""),
                }
                for m in merged
            ],
            "recent_commits": [
                {
                    "short_id": c.get("short_id"),
                    "title": c.get("title"),
                    "author": c.get("author_name"),
                    "when": _fmt_iso_local(c.get("created_at", "")),
                }
                for c in commits
            ],
        }
    except Exception as e:
        return {"error": f"Ошибка GitLab overview для {name}: {e}"}


def _local_git_grep(pid: int, queries: list[str], max_hits: int = 5) -> list[dict] | None:
    """Fast (~30ms) local code search if repo exists on Mac."""
    repo = None
    for cand in LOCAL_REPO_DIRS.get(pid, []):
        if (cand / ".git").exists():
            repo = cand
            break
    if not repo:
        return None
    hits = []
    seen_files = set()
    for q in queries[:2]:
        try:
            out = subprocess.check_output(
                ["git", "grep", "-n", "-i", "-F", "-m", "2", "--", q],
                cwd=repo,
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
        except Exception:
            continue
        for line in out.splitlines():
            parts = line.split(":", 2)
            if len(parts) < 3:
                continue
            fp, ln, txt = parts
            if fp in seen_files or fp.startswith(("test/", "packages/", "ios/Pods/", "build/")):
                continue
            seen_files.add(fp)
            hits.append({"path": f"{fp}:{ln}", "snippet": txt.strip()[:160]})
            if len(hits) >= max_hits:
                return hits
    return hits


def gitlab_search_feature(project: str, query: str, alt_query: str = "") -> dict:
    """Fast search of current codebase + GitLab MRs to check if/how a feature is implemented."""
    resolved = resolve_project(project)
    if not resolved:
        return {"error": f"Проект '{project}' не найден в GitLab"}
    pid, name, path = resolved
    queries = [q.strip() for q in (query, alt_query) if (q or "").strip()]
    if not queries:
        return {"error": "Не указан поисковый запрос"}

    def _search_scope(scope: str, q: str, per_page: int = 4):
        try:
            enc = urllib.parse.quote(q)
            return _glab_get(
                f"projects/{pid}/search?scope={scope}&search={enc}&per_page={per_page}",
                ttl=45.0,
                timeout=4.5,
            ) or []
        except Exception:
            return []

    local_hits = _local_git_grep(pid, queries, max_hits=5)
    blobs, mrs = [], []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = []
        # Search MRs in GitLab (fast, shows recent/planned features)
        for q in queries[:2]:
            futs.append(("mrs", ex.submit(_search_scope, "merge_requests", q, 4)))
        # Only hit slower GitLab blobs search if no local clone is present
        if local_hits is None:
            futs.append(("blobs", ex.submit(_search_scope, "blobs", queries[0], 4)))
        for kind, f in futs:
            res = f.result()
            if kind == "blobs":
                blobs.extend(res)
            else:
                mrs.extend(res)

    if local_hits is not None:
        code_hits = local_hits
    else:
        seen_paths = set()
        code_hits = []
        for b in blobs:
            fp = b.get("path") or b.get("filename") or ""
            if fp in seen_paths:
                continue
            seen_paths.add(fp)
            snippet = re.sub(r"\s+", " ", (b.get("data") or "")).strip()[:160]
            code_hits.append({"path": fp, "snippet": snippet})
            if len(code_hits) >= 5:
                break

    seen_mr = set()
    mr_hits = []
    for m in mrs:
        iid = m.get("iid")
        if iid in seen_mr:
            continue
        seen_mr.add(iid)
        mr_hits.append({
            "iid": iid,
            "state": m.get("state"),
            "title": m.get("title", ""),
            "updated": _fmt_iso_local(m.get("merged_at") or m.get("updated_at") or ""),
        })
        if len(mr_hits) >= 5:
            break

    return {
        "project": name,
        "path": path,
        "queries": queries,
        "code_source": "local_repo" if local_hits is not None else "gitlab_api",
        "code_matches": code_hits,
        "mr_matches": mr_hits,
    }


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "pipelines"
    arg = sys.argv[2] if len(sys.argv) > 2 else ""
    if cmd == "pipelines":
        print(json.dumps(gitlab_pipelines(arg), ensure_ascii=False, indent=2))
    elif cmd == "overview":
        print(json.dumps(gitlab_project_overview(arg), ensure_ascii=False, indent=2))
    elif cmd == "mrs":
        print(json.dumps(gitlab_merge_requests(arg), ensure_ascii=False, indent=2))
    elif cmd == "search":
        q = sys.argv[3] if len(sys.argv) > 3 else ""
        print(json.dumps(gitlab_search_feature(arg, q), ensure_ascii=False, indent=2))
