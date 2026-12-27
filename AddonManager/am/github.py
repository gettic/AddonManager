"""Latest versions and downloads from each addon's public GitHub repo (Releases API).

No login and no token: GitHub allows 60 API calls an hour per PC, so results are
cached for a few minutes in cache.json. Only a repo's own release download links
(https://github.com/<repo>/releases/download/...) are accepted. Nothing about the
player or the game is sent: the request is the repo name and a neutral User-Agent.
"""

import dataclasses
import datetime
import json
import logging
import os
import re
import threading
import time
import urllib.parse

from am import config, download, versions
from am import manifest as manifest_mod

log = logging.getLogger(__name__)

API_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
CACHE_SECONDS = 10 * 60
_DIGEST_RE = re.compile(r"sha256:([0-9a-f]{64})", re.IGNORECASE)   # used with fullmatch
_MAIN_TAG_RE = re.compile(r"[vV]?[0-9].*", re.DOTALL)   # an addon's own tags: v1.2.0 / 1.2.0
PER_PAGE = 100   # releases per list request (GitHub's most)
MAX_PAGES = 3    # more pages only while a wanted stream has nothing at all yet


class ReleaseError(Exception):
    """kind: no_release, beta_only (only pre-releases while betas are off), no_asset,
    not_out (a tag-prefixed entry, e.g. a guide pack, with no release of its own yet),
    rate_limited, offline, timeout, certificate, bad.
    wait: seconds until GitHub's limit resets (rate_limited). version: for beta_only, the
    test version that is out (shown under Latest when it is installed)."""

    def __init__(self, kind, detail="", wait=0, version=""):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.wait = wait
        self.version = version


def api_base(override=None, allow_local=False):
    """The real GitHub API; a local fake (path or localhost URL) only in test/dev mode."""
    if override and allow_local:
        url = manifest_mod.to_url(override)
        if manifest_mod.url_allowed(url, True):
            return url.rstrip("/")
    return config.GITHUB_API


def _trim(release):
    """Keep only what we need from a release (also what goes into the cache)."""
    if not isinstance(release, dict) or not isinstance(release.get("tag_name"), str):
        raise ReleaseError("bad", "no tag_name")
    raw_assets = release.get("assets")
    assets = []
    for a in raw_assets if isinstance(raw_assets, list) else []:
        if isinstance(a, dict) and isinstance(a.get("name"), str):
            url, digest, size, state = (a.get("browser_download_url"), a.get("digest"),
                                        a.get("size"), a.get("state"))
            assets.append({"name": a["name"], "url": url if isinstance(url, str) else "",
                           "digest": digest if isinstance(digest, str) else "",
                           "size": size if isinstance(size, int) and size > 0 else 0,
                           "state": state if isinstance(state, str) else "uploaded"})
    return {"tag": release["tag_name"], "prerelease": release.get("prerelease") is True,
            "assets": assets}


def valid_release(release):
    """True if a (cached) release has exactly the shape _trim makes
    ("prerelease" may be missing in older cache entries: then it is a normal release)."""
    if not isinstance(release, dict) or not isinstance(release.get("tag"), str):
        return False
    if not isinstance(release.get("prerelease", False), bool):
        return False
    assets = release.get("assets")
    if not isinstance(assets, list):
        return False
    types = {"name": str, "url": str, "digest": str, "size": int, "state": str}
    return all(isinstance(a, dict) and all(isinstance(a.get(k), t) for k, t in types.items())
               for a in assets)


def _cached(cache, key):
    """A cache entry {"time": number, "release": valid} or None."""
    entry = cache.get(key)
    if (isinstance(entry, dict) and isinstance(entry.get("time"), (int, float))
            and not isinstance(entry.get("time"), bool) and valid_release(entry.get("release"))):
        return entry
    return None


def cache_key(base, repo, prefix=""):
    """Cache key of a repo's newest normal release + newest pre-release (of the stream
    with that tag prefix; the plain key is the addon's own tags, as before)."""
    return f"{base}|{repo}|releases" + (f"|{prefix}" if prefix else "")


def _cached_releases(cache, key):
    """A cache entry {"time", "release": stable or None, "beta": pre-release or None},
    or None if missing or damaged."""
    entry = cache.get(key)
    if not (isinstance(entry, dict) and isinstance(entry.get("time"), (int, float))
            and not isinstance(entry.get("time"), bool)):
        return None
    stable, beta = entry.get("release"), entry.get("beta")
    if (stable is not None and not valid_release(stable)) or \
            (beta is not None and not valid_release(beta)):
        return None
    return {"time": entry["time"], "release": stable, "beta": beta}


def _get_json(url, repo, timeout):
    """GET a GitHub API URL -> parsed JSON, errors as ReleaseError."""
    try:
        data = download.fetch_bytes(url, timeout=timeout, headers=API_HEADERS)
    except download.DownloadError as e:
        if e.kind == "rate_limited":
            raise ReleaseError("rate_limited", e.detail, wait=e.wait) from e
        if e.kind == "http" and e.code == 404:
            raise ReleaseError("no_release", repo) from e
        if e.kind in ("offline", "timeout"):
            # A missing local fake file (file://) also lands here: treat as "no release".
            if url.startswith("file:") and e.kind == "offline":
                raise ReleaseError("no_release", repo) from e
            raise ReleaseError(e.kind, e.detail) from e
        if e.kind == "certificate":
            raise ReleaseError("certificate", e.detail) from e
        raise ReleaseError("bad", e.detail) from e
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise ReleaseError("bad", f"not JSON: {e}") from e


def _published(raw):
    """A release's published_at as an aware datetime, or None if missing or unreadable."""
    value = raw.get("published_at")
    if not isinstance(value, str):
        return None
    try:
        when = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when


def _newer(a, b, prefix=""):
    """True if candidate a = (release, published, list position) beats b: the higher version;
    same or not comparable -> the later published_at; no dates (or equal) -> earlier in the list."""
    c = versions.compare(plain_tag(a[0]["tag"], prefix), plain_tag(b[0]["tag"], prefix))
    if c in (1, -1):
        return c == 1
    if a[1] is not None and b[1] is not None and a[1] != b[1]:
        return a[1] > b[1]
    return a[2] < b[2]


def in_stream(tag, prefix=""):
    """True if a release tag belongs to the stream: no prefix = the addon's own tags
    (v1.2.0, 1.2.0-beta.1; never a pack's alliance-v...); a prefix = <prefix>v<version> or
    <prefix><version> with a version that can be compared (strict: odd tags are skipped)."""
    tag = (tag or "").strip()
    if not prefix:
        return bool(_MAIN_TAG_RE.fullmatch(tag))
    if tag[:len(prefix)].lower() != prefix.lower():
        return False
    return versions.parse_full(plain_tag(tag, prefix)) is not None


def _pick_stream(cands, prefix):
    """(newest normal, newest pre-release published after it) of one stream, as candidates."""
    stable = beta = None
    for cand in cands:
        if not in_stream(cand[0]["tag"], prefix):
            continue
        if cand[0]["prerelease"]:
            if beta is None or _newer(cand, beta, prefix):
                beta = cand
        elif stable is None or _newer(cand, stable, prefix):
            stable = cand
    if beta is not None and stable is not None:
        if beta[1] is not None and stable[1] is not None:
            stale = beta[1] < stable[1]
        else:
            stale = beta[2] > stable[2]
        if stale:   # pre-releases older than the newest normal release don't matter
            beta = None
    return stable, beta


def newest_streams(repo, base, prefixes=("",), timeout=20):
    """GET <base>/repos/<repo>/releases (up to 100 in one call) -> {prefix: (newest normal
    release or None, newest pre-release published after it or None)} for each wanted tag
    prefix ("" = the addon's own tags). One list for all streams of the repo. GitHub's list is
    not in version order (v0.0.1-beta.9 can come before beta.10), so the newest is picked by
    version (see _newer), never by list position. A pre-release published before the chosen
    normal release of its stream is ignored (by published_at; without dates, by list
    position). A beta is what GitHub flags as a pre-release (whatever its tag). Drafts are
    skipped. A full page where a wanted stream has nothing at all is followed by the next
    page (at most MAX_PAGES)."""
    if not manifest_mod.is_safe_repo(repo):
        raise ReleaseError("bad", f"repo {repo!r}")
    prefixes = list(dict.fromkeys(prefixes or ("",)))
    url = f"{base}/repos/{repo}/releases"
    file_api = url.startswith("file:")   # the file-based fake API (dev only) has no query
    cands, picked, pos = [], {}, 0
    for page in range(1, MAX_PAGES + 1):
        page_url = url if file_api else f"{url}?per_page={PER_PAGE}" + (
            f"&page={page}" if page > 1 else "")
        data = _get_json(page_url, repo, timeout)
        if not isinstance(data, list):
            raise ReleaseError("bad", "release list is not a list")
        for raw in data:
            pos += 1
            if not isinstance(raw, dict) or raw.get("draft"):
                continue
            try:
                release = _trim(raw)
            except ReleaseError:
                log.warning("Unreadable release in %s skipped", repo)
                continue
            cands.append((release, _published(raw), pos))
        picked = {p: _pick_stream(cands, p) for p in prefixes}
        if file_api or len(data) < PER_PAGE or all(
                st is not None or be is not None for st, be in picked.values()):
            break
    return {p: ((st[0] if st else None), (be[0] if be else None))
            for p, (st, be) in picked.items()}


def newest_releases(repo, base, timeout=20):
    """The addon's own stream of newest_streams (no tag prefix): (normal, pre-release)."""
    return newest_streams(repo, base, ("",), timeout)[""]


def choose(stable, beta, show_betas, prefix=""):
    """(release, is_beta) to offer. The pre-release (published after the newest normal
    release) only with show_betas, and not if its version is the same or lower; a tag
    that can't be compared (e.g. v1.1.0beta) counts as newer, as it was published later."""
    if show_betas and beta is not None and (
            stable is None
            or versions.compare(plain_tag(beta["tag"], prefix),
                                plain_tag(stable["tag"], prefix)) not in (0, -1)):
        return beta, True
    if stable is None:
        if beta is not None:   # only test versions so far: offered once betas are switched on
            raise ReleaseError("beta_only", f"only pre-releases ({beta['tag']})",
                               version=plain_tag(beta["tag"], prefix))
        raise ReleaseError("no_release", "no releases")
    return stable, False


def latest_release(repo, base, timeout=20):
    """GET <base>/repos/<repo>/releases/latest (never drafts or pre-releases).
    Used by the app's own update, which stays on normal releases."""
    if not manifest_mod.is_safe_repo(repo):
        raise ReleaseError("bad", f"repo {repo!r}")
    return _trim(_get_json(f"{base}/repos/{repo}/releases/latest", repo, timeout))


def parse_digest(value):
    """GitHub's asset digest "sha256:<hex>" -> "<hex>" (lower case), else "".
    A digest in another form is logged: the install then relies on the zip/.toc checks."""
    m = _DIGEST_RE.fullmatch(value) if isinstance(value, str) else None
    if m:
        return m.group(1).lower()
    if value:
        log.warning("Release digest not understood (no hash check): %r", str(value)[:80])
    return ""


def plain_tag(tag, prefix=""):
    """Tag "v1.3.0" or "1.3.0" -> "1.3.0"; with a prefix, "alliance-v1.3.0" -> "1.3.0"."""
    tag = (tag or "").strip()
    if prefix and tag[:len(prefix)].lower() == prefix.lower():
        tag = tag[len(prefix):]
    return tag[1:] if tag[:1] in ("v", "V") else tag


def pick_asset(release, folder, prefix=""):
    """The zip to install: <folder>-<version>.zip or <folder>-v<version>.zip,
    else the only .zip in the release. With a tag prefix (a pack sharing its repo) only
    exactly <folder>-v<version>.zip. None if there's no usable one."""
    version = plain_tag(release["tag"], prefix)
    wanted = {f"{folder}-v{version}.zip".lower()}
    if not prefix:
        wanted.add(f"{folder}-{version}.zip".lower())
    assets = [a for a in release["assets"] if a.get("state", "uploaded") == "uploaded"]
    for a in assets:
        if a["name"].lower() in wanted:
            return a
    if prefix:
        return None
    zips = [a for a in assets if a["name"].lower().endswith(".zip")]
    return zips[0] if len(zips) == 1 else None


def download_allowed(url, repo, allow_local):
    """Only this repo's own release downloads: https://github.com/<repo>/releases/download/...
    with no port, no user name, no query and no '..' or %-escapes in the path."""
    if not isinstance(url, str):
        return False
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    if (parts.scheme == "https" and parts.netloc.lower() == "github.com" and port is None
            and not parts.query and not parts.fragment
            and ".." not in parts.path and "%" not in parts.path and "\\" not in parts.path
            and parts.path.lower().startswith(f"/{repo.lower()}/releases/download/")):
        return True
    if allow_local and parts.scheme in ("file", "http"):
        return manifest_mod.url_allowed(url, True)
    return False


def apply_release(addon, release, allow_local, beta=False, beta_version="", stable_version=""):
    """A copy of addon with version, url, sha256 and size from the release
    (beta: it is a pre-release; beta_version: the newest pre-release's version, offered
    or not; stable_version: the newest normal release's version). Outside dev mode the copy has strict_hosts set: every redirect of its
    download must stay on https GitHub hosts (see download.github_host_ok)."""
    version = plain_tag(release["tag"], addon.tag_prefix)
    if not version or not manifest_mod._VERSION_RE.fullmatch(version):
        raise ReleaseError("bad", f"tag {release['tag']!r}")
    asset = pick_asset(release, addon.folder, addon.tag_prefix)
    if asset is None:
        raise ReleaseError("no_asset", f"{addon.repo} {release['tag']}")
    if not download_allowed(asset["url"], addon.repo, allow_local):
        raise ReleaseError("bad", f"download not allowed: {asset['url']}")
    size = asset["size"] if isinstance(asset["size"], int) and asset["size"] > 0 else 0
    return dataclasses.replace(addon, version=version, url=asset["url"],
                               sha256=parse_digest(asset["digest"]), size=size,
                               strict_hosts=not allow_local, beta=bool(beta),
                               beta_version=beta_version or "",
                               stable_version=stable_version or "")

def load_cache(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(path, cache):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=1)
        os.replace(tmp, path)
    except OSError:
        log.warning("Could not save the GitHub cache %s", path)


def _apply_pair(addon, pair, allow_local, show_betas):
    """addon filled in from (newest normal release, newest pre-release). A tag-prefixed
    entry (a pack) with no release in its stream yet: ReleaseError "not_out"."""
    prefix = addon.tag_prefix
    try:
        release, is_beta = choose(pair[0], pair[1], show_betas, prefix)
    except ReleaseError as e:
        if prefix and e.kind == "no_release":
            raise ReleaseError("not_out", f"no {prefix} release yet") from e
        raise
    # The beta's version, if it's one the box would offer (so an installed normal
    # version is never mistaken for it).
    beta_version = ""
    if pair[1] is not None and choose(pair[0], pair[1], True, prefix)[1]:
        beta_version = plain_tag(pair[1]["tag"], prefix)
    stable_version = plain_tag(pair[0]["tag"], prefix) if pair[0] is not None else ""
    return apply_release(addon, release, allow_local, is_beta, beta_version, stable_version)


def cached_preview(known, base=None, allow_local=False, cache_file=None, show_betas=False):
    """The last known list for the instant start-up view, from what is already on this PC
    (no network, nothing saved): known = settings' [[folder, name], ...]; the latest
    versions come from cache.json (any age). The repo of a folder is the one in
    BUILTIN_LIST, else the only cached repo with that name. Returns Addons; those without
    cached data have version "". Never raises."""
    base = base or config.GITHUB_API
    out = []
    try:
        cache = load_cache(cache_file) if cache_file else {}
        builtin = {a.get("folder"): a for a in (config.BUILTIN_LIST.get("addons", [])
                                                 + config.BUILTIN_LIST.get("packs", [])
                                                 + config.BUILTIN_LIST.get("extras", []))
                   if isinstance(a, dict)}
        by_name = {}
        prefix, suffix = base + "|", "|releases"
        for k in cache:
            if isinstance(k, str) and k.startswith(prefix) and k.endswith(suffix):
                repo = k[len(prefix):-len(suffix)]
                by_name.setdefault(repo.rsplit("/", 1)[-1].lower(), []).append(repo)
        for item in known if isinstance(known, list) else []:
            if not (isinstance(item, (list, tuple)) and len(item) == 2
                    and all(isinstance(x, str) for x in item)
                    and manifest_mod.is_safe_folder(item[0])):
                continue
            folder, name = item
            addon = manifest_mod.Addon(folder=folder, name=name, version="", url="")
            same = by_name.get(folder.lower(), [])
            known_entry = builtin.get(folder) or {}
            repo = known_entry.get("repo") or (same[0] if len(same) == 1 else "")
            prefix = known_entry.get("tag_prefix") or ""
            if not manifest_mod.is_safe_prefix(prefix):
                prefix = ""
            parent = known_entry.get("parent")
            if manifest_mod.is_safe_folder(parent):
                addon = dataclasses.replace(addon, parent=parent,
                                            with_parent=known_entry.get("with_parent") is True,
                                            last_parent=manifest_mod.last_parent(known_entry))
            after = known_entry.get("after")
            if manifest_mod.is_safe_folder(after):
                addon = dataclasses.replace(addon, after=after)
            if repo and manifest_mod.is_safe_repo(repo):
                addon = dataclasses.replace(addon, repo=repo, tag_prefix=prefix)
                entry = _cached_releases(cache, cache_key(base, repo, prefix))
                if entry is not None:
                    try:
                        addon = _apply_pair(addon, (entry["release"], entry["beta"]),
                                            allow_local, show_betas)
                    except Exception:
                        pass   # shown without a latest version until the check is done
            out.append(addon)
    except Exception:
        log.exception("Last known list unreadable")
    return out


MAX_PARALLEL = 3   # GitHub asks clients not to flood it: at most 3 requests at once


def _stops_others(exc):
    """A 403/429 from GitHub (rate limit or refusal): start no further requests this run."""
    if isinstance(exc, ReleaseError) and exc.kind == "rate_limited":
        return True
    cause = getattr(exc, "__cause__", None)
    return isinstance(cause, download.DownloadError) and cause.code in (403, 429)


def _fetch_all(repos, base, fetch=None):
    """newest_releases for each repo (each once), at most MAX_PARALLEL at a time.
    Returns {repo: ("ok", pair) or ("error", exception)}. After a 403/429 no new request
    is started: the rest get ReleaseError("rate_limited") with the stopping error's wait (callers then use the cache,
    as for a real rate limit). Never raises."""
    fetch = fetch or newest_releases
    todo = list(dict.fromkeys(repos))
    results = {}
    lock = threading.Lock()
    stop = threading.Event()
    stop_wait = [0]   # the stopping error's wait, given to the repos not asked

    def worker():
        while True:
            with lock:
                if not todo:
                    return
                repo = todo.pop(0)
                if stop.is_set():
                    results[repo] = ("error", ReleaseError(
                        "rate_limited", "not asked: GitHub refused an earlier request",
                        wait=stop_wait[0]))
                    continue
            try:
                value = ("ok", fetch(repo, base))
            except Exception as e:   # handled per addon by the caller, as before
                value = ("error", e)
                if _stops_others(e):
                    with lock:
                        wait = getattr(e, "wait", 0)
                        if isinstance(wait, (int, float)) and wait > stop_wait[0]:
                            stop_wait[0] = wait
                    stop.set()
            with lock:
                results[repo] = value

    n = min(MAX_PARALLEL, len(todo))
    if n <= 1:
        worker()
        return results
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def resolve_all(addons, base=None, allow_local=False, cache_file=None, use_fresh_cache=True,
                now=None, show_betas=False):
    """Fill in repo-based addons from GitHub. Returns (addons, problems) where
    problems maps folder -> ReleaseError. Addons without a repo pass through.
    show_betas: offer a pre-release when it is newer than the newest normal release.
    The cache (if cache_file) is used when fresh (and use_fresh_cache), and whenever
    GitHub is rate-limiting this PC. Damaged cache entries are dropped and fetched again;
    a problem with one addon never stops the others."""
    base = base or config.GITHUB_API
    now = time.time() if now is None else now
    cache = load_cache(cache_file) if cache_file else {}
    changed = False
    result, problems = [], {}
    # 1. What each addon has in the cache, and which repos must be asked (in list order).
    plans = []
    for addon in addons:
        if not addon.repo:
            plans.append(None)
            continue
        # An entry from v0.2.0 (latest normal release only): kept as a stale fallback until
        # the first successful fetch replaces it. Never for a tag-prefixed stream.
        old_key = f"{base}|{addon.repo}"
        old = None if addon.tag_prefix else _cached(cache, old_key)
        if old is None and old_key in cache and not addon.tag_prefix:
            cache.pop(old_key, None)
            changed = True
        key = cache_key(base, addon.repo, addon.tag_prefix)
        cached = _cached_releases(cache, key)
        if cached is None and key in cache:
            log.warning("Damaged cache entry for %s dropped", addon.repo)
            cache.pop(key, None)
            changed = True
        fallback = cached   # used when GitHub is rate-limiting this PC
        if fallback is None and old is not None:
            fallback = {"time": old["time"],
                        "release": dict(old["release"], prerelease=False), "beta": None}
        fresh = bool(cached and use_fresh_cache and 0 <= now - cached["time"] < CACHE_SECONDS)
        plans.append((old_key, key, cached, fallback, fresh))
    # 2. Ask GitHub for the repos that need it: a few at a time (see _fetch_all). One
    # request per repo, for every stream (tag prefix) of it in the list.
    streams = {}
    for a, p in zip(addons, plans):
        if p:
            streams.setdefault(a.repo, []).append(a.tag_prefix)

    def fetch(repo, base):
        wanted = tuple(dict.fromkeys(streams[repo]))
        if wanted == ("",):   # the usual case: the addon's own tags only
            return {"": newest_releases(repo, base)}
        return newest_streams(repo, base, wanted)
    fetched = _fetch_all([a.repo for a, p in zip(addons, plans) if p and not p[4]], base, fetch)
    # 3. Results in list order, exactly as before (one addon's problem never stops another).
    for addon, plan in zip(addons, plans):
        if plan is None:
            result.append(addon)
            continue
        old_key, key, cached, fallback, fresh = plan
        try:
            pair = None
            if fresh:
                pair = cached["release"], cached["beta"]
            if pair is None:
                try:
                    status, value = fetched[addon.repo]
                    if status == "error":
                        raise value
                    pair = value[addon.tag_prefix]
                    cache[key] = {"time": now, "release": pair[0], "beta": pair[1]}
                    if cache.pop(old_key, None) is not None:
                        log.info("Old cache entry for %s replaced", addon.repo)
                    changed = True
                except ReleaseError as e:
                    if e.kind == "rate_limited" and fallback:
                        log.info("GitHub limit reached; using cached %s", addon.repo)
                        pair = fallback["release"], fallback["beta"]
                    else:
                        raise
            result.append(_apply_pair(addon, pair, allow_local, show_betas))
        except ReleaseError as e:
            log.warning("Release of %s: %s", addon.repo, e)
            problems[addon.folder] = e
            result.append(addon)
        except Exception as e:  # last resort: never let one addon blank the whole list
            log.exception("Release of %s unreadable", addon.repo)
            if cache.pop(key, None) is not None:
                changed = True
            problems[addon.folder] = ReleaseError("bad", repr(e))
            result.append(addon)
    if cache_file and changed:
        save_cache(cache_file, cache)
    return result, problems


def load_list(location, allow_local=False):
    """The guild's addon list. If the real list can't be read, or has no usable
    addon in it, use the built-in copy."""
    builtin = bool(location) and location == config.DEFAULT_MANIFEST_URL
    try:
        m = manifest_mod.load(location, allow_local=allow_local)
    except manifest_mod.ManifestError as e:
        if builtin and e.kind != "too_new":
            log.warning("Addon list failed (%s); using the built-in list", e)
            return manifest_mod.parse(json.dumps(config.BUILTIN_LIST), location)
        raise
    if builtin and not m.addons:
        log.warning("Addon list has no usable addons; using the built-in list")
        return manifest_mod.parse(json.dumps(config.BUILTIN_LIST), location)
    return m