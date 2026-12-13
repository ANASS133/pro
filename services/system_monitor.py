"""Lightweight real-time system and scraper resource monitor using psutil.

Provides actual host RAM/CPU metrics, JobScout process RAM, deduplicated RAM
for scraper subprocesses and automation browser instances, and active scraper
worker counts with minimal overhead via a short TTL cache and non-blocking CPU
sampling.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from typing import Any, Dict, Iterable, Optional, Set, Tuple

import psutil

logger = logging.getLogger(__name__)

_BYTES_PER_MB = 1024.0 * 1024.0
_BYTES_PER_GB = 1024.0 * 1024.0 * 1024.0

# Known scraper / browser executable name fragments (lowercased, without path)
_SCRAPER_EXEC_NAMES: Tuple[str, ...] = (
    "google-maps-scraper",
    "chromedriver",
    "geckodriver",
    "msedgedriver",
    "playwright",
)

_BROWSER_EXEC_NAMES: Tuple[str, ...] = (
    "chrome",
    "chromium",
    "chrome-headless-shell",
    "headless_shell",
    "msedge",
    "firefox",
)

# Command-line markers that identify an automation/scraper browser instance
# (so we never count the user's normal desktop browser tabs as scraper RAM).
_AUTOMATION_CMDLINE_MARKERS: Tuple[str, ...] = (
    "ms-playwright",
    "google-maps-scraper",
    "--enable-automation",
    "--test-type=webdriver",
    "webdriver",
    "selenium",
    "chromedriver",
    "--headless",
    "--remote-debugging-pipe",
    "jobscout",
)


class SystemResourceMonitor:
    """Thread-safe, low-overhead resource collector backed by psutil."""

    def __init__(self, cache_ttl_seconds: float = 1.5) -> None:
        self._cache_ttl = max(0.0, float(cache_ttl_seconds))
        self._lock = threading.Lock()
        self._cached_payload: Optional[Dict[str, Any]] = None
        self._cached_at: float = 0.0
        self._pid = os.getpid()
        self._main_proc = psutil.Process(self._pid)
        # Store process-wide (not thread-local) CPU times so threaded Flask workers
        # always compute real deltas without blocking.
        try:
            self._last_cpu_times = psutil.cpu_times()
        except Exception:
            self._last_cpu_times = None

    def _sample_cpu_percent(self) -> float:
        """Compute non-blocking system-wide CPU % from psutil.cpu_times() deltas."""
        try:
            curr = psutil.cpu_times()
            prev = self._last_cpu_times
            self._last_cpu_times = curr
            if prev is None:
                return round(float(psutil.cpu_percent(interval=None)), 1)
            prev_total = sum(prev)
            curr_total = sum(curr)
            total_delta = curr_total - prev_total
            if total_delta <= 0:
                return 0.0
            idle_delta = float(getattr(curr, "idle", 0.0)) - float(getattr(prev, "idle", 0.0))
            # On Linux/macOS, iowait is also idle time if present
            if hasattr(curr, "iowait") and hasattr(prev, "iowait"):
                idle_delta += float(curr.iowait) - float(prev.iowait)
            busy_delta = max(0.0, total_delta - max(0.0, idle_delta))
            pct = (busy_delta / total_delta) * 100.0
            return round(max(0.0, min(100.0, pct)), 1)
        except Exception:
            try:
                return round(float(psutil.cpu_percent(interval=None)), 1)
            except Exception:
                return 0.0

    @staticmethod
    def _safe_rss_bytes(proc: psutil.Process) -> int:
        try:
            mem = proc.memory_info()
            return int(getattr(mem, "rss", 0) or 0)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            return 0

    @staticmethod
    def _normalize_name(name: Optional[str]) -> str:
        raw = str(name or "").strip().lower()
        if raw.endswith(".exe"):
            raw = raw[:-4]
        return raw

    @classmethod
    def _is_scraper_binary(cls, proc_name: str) -> bool:
        return any(marker in proc_name for marker in _SCRAPER_EXEC_NAMES)

    @classmethod
    def _is_browser_binary(cls, proc_name: str) -> bool:
        return any(proc_name == b or proc_name.startswith(b) for b in _BROWSER_EXEC_NAMES)

    @staticmethod
    def _looks_like_automation_browser(cmdline: Optional[Iterable[str]]) -> bool:
        if not cmdline:
            return False
        joined = " ".join(str(part) for part in cmdline).lower()
        return any(marker in joined for marker in _AUTOMATION_CMDLINE_MARKERS)

    def _collect_subprocess_and_browser_ram(self) -> Tuple[int, int, int]:
        """Return (combined_rss_bytes, subprocess_count, live_driver_count) without double-counting."""
        seen_pids: Set[int] = {self._pid}
        combined_rss = 0
        matched_count = 0
        live_driver_count = 0

        # 1. All direct & nested descendants of JobScout (Playwright, Chrome, chromedriver,
        #    google-maps-scraper.exe, Python helper subprocesses, etc.).
        try:
            children = self._main_proc.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            children = []

        for child in children:
            pid = getattr(child, "pid", None)
            if pid is None or pid in seen_pids:
                continue
            seen_pids.add(pid)
            rss = self._safe_rss_bytes(child)
            if rss > 0:
                combined_rss += rss
                matched_count += 1
            try:
                cname = self._normalize_name(child.name())
                if self._is_scraper_binary(cname):
                    live_driver_count += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                pass

        # 2. Scan for detached/orphaned scraper binaries or automation browsers not already in seen_pids.
        #    Only fetch name first to keep Windows process iteration very fast; inspect cmdline/memory_info
        #    strictly for matching scraper/browser executables.
        try:
            for proc in psutil.process_iter(attrs=["pid", "name"]):
                info = proc.info
                pid = info.get("pid")
                if pid is None or pid in seen_pids:
                    continue
                pname = self._normalize_name(info.get("name"))
                if not pname:
                    continue

                is_scraper = self._is_scraper_binary(pname)
                is_browser = (not is_scraper) and self._is_browser_binary(pname)
                if not is_scraper and not is_browser:
                    continue

                if is_browser:
                    try:
                        cmdline = proc.cmdline()
                    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                        continue
                    if not self._looks_like_automation_browser(cmdline):
                        continue

                seen_pids.add(pid)
                rss = self._safe_rss_bytes(proc)
                if rss > 0:
                    combined_rss += rss
                    matched_count += 1
                if is_scraper:
                    live_driver_count += 1
        except Exception as exc:
            logger.debug("Process scan skipped/partial: %s", exc)

        return combined_rss, matched_count, live_driver_count

    @staticmethod
    def _count_active_workers(live_driver_count: int = 0) -> int:
        """Count active scraper workers across JobScout runtime managers without blocking."""
        total = 0

        # Check main Flask app runtime registries if loaded
        app_mod = sys.modules.get("app") or sys.modules.get("__main__")
        if app_mod is not None:
            # 1. Auto-extraction parallel workers
            try:
                jobs = getattr(app_mod, "auto_extraction_jobs", None)
                if isinstance(jobs, dict):
                    for job in list(jobs.values()):
                        if not isinstance(job, dict):
                            continue
                        if str(job.get("status", "")).lower() == "running":
                            w_count = int(job.get("active_workers") or 0)
                            if w_count <= 0:
                                workers_map = job.get("workers")
                                if isinstance(workers_map, dict):
                                    w_count = sum(
                                        1
                                        for w in workers_map.values()
                                        if isinstance(w, dict)
                                        and str(w.get("status", "")).lower() in ("working", "running", "active")
                                    )
                            total += max(w_count, 1)
            except Exception:
                pass

            # 2. Active multi-portal search runs
            try:
                runs = getattr(app_mod, "search_runs", None)
                if isinstance(runs, dict):
                    for run in list(runs.values()):
                        if isinstance(run, dict) and str(run.get("status", "")).lower() == "running":
                            total += 1
            except Exception:
                pass

            # 3. Ausbildungen quick-scrape / update jobs
            try:
                ab_jobs = getattr(app_mod, "ausbildungen_update_jobs", None)
                if isinstance(ab_jobs, dict):
                    for job in list(ab_jobs.values()):
                        if isinstance(job, dict) and str(job.get("status", "")).lower() == "running":
                            total += 1
            except Exception:
                pass

            # 4. Standalone Google Maps jobs
            try:
                gm_jobs = getattr(app_mod, "google_maps_jobs", None)
                if isinstance(gm_jobs, dict):
                    for job in list(gm_jobs.values()):
                        if isinstance(job, dict) and str(job.get("status", "")).lower() == "running":
                            total += max(int(job.get("concurrency") or 1), 1)
            except Exception:
                pass

        # 5. Shared search_state runs (in case app_mod did not expose them or routes/search.py updated it)
        try:
            search_state = sys.modules.get("services.search_state")
            if search_state is not None:
                ss_runs = getattr(search_state, "search_runs", None)
                app_runs = getattr(app_mod, "search_runs", None) if app_mod is not None else None
                if isinstance(ss_runs, dict) and ss_runs is not app_runs:
                    for run in list(ss_runs.values()):
                        if isinstance(run, dict) and str(run.get("status", "")).lower() == "running":
                            total += 1
        except Exception:
            pass

        # 6. LinkedIn JobSpy active worker threads
        try:
            li_mod = sys.modules.get("services.linkedin_jobspy_scraper")
            if li_mod is not None:
                mgr = getattr(li_mod, "linkedin_jobspy_manager", None)
                threads = getattr(mgr, "_threads", None)
                if isinstance(threads, dict):
                    total += sum(1 for t in list(threads.values()) if t is not None and t.is_alive())
        except Exception:
            pass

        # 7. BundesAPI discovery active worker threads
        try:
            ba_mod = sys.modules.get("services.bundesapi_discovery")
            if ba_mod is not None:
                ba_disc = getattr(ba_mod, "bundesapi_discovery", None)
                if ba_disc is not None and hasattr(ba_disc, "_reap_stale_workers"):
                    ba_disc._reap_stale_workers()
                ba_workers = getattr(ba_mod, "_ACTIVE_WORKERS", None)
                if isinstance(ba_workers, dict):
                    for entry in list(ba_workers.values()):
                        if isinstance(entry, dict):
                            t = entry.get("thread")
                            if t is None or (hasattr(t, "is_alive") and t.is_alive()):
                                total += 1
                        elif entry is not None:
                            if hasattr(entry, "is_alive") and entry.is_alive():
                                total += 1
                            elif hasattr(entry, "is_set") and not entry.is_set():
                                total += 1
        except Exception:
            pass

        # Fallback: if no Python-level tracker reported a worker but live scraper driver
        # binaries (e.g., google-maps-scraper.exe / chromedriver) are actively running.
        if total == 0 and live_driver_count > 0:
            total = live_driver_count

        return int(total)

    def get_snapshot(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Collect (or return cached) real-time system & JobScout resource metrics."""
        now = time.monotonic()
        with self._lock:
            if (
                not force_refresh
                and self._cached_payload is not None
                and (now - self._cached_at) < self._cache_ttl
            ):
                return dict(self._cached_payload)

            vm = psutil.virtual_memory()
            cpu_pct = self._sample_cpu_percent()
            jobscout_rss = self._safe_rss_bytes(self._main_proc)
            subproc_rss, subproc_count, live_driver_count = self._collect_subprocess_and_browser_ram()
            active_workers = self._count_active_workers(live_driver_count=live_driver_count)

            ram_total_gb = round(vm.total / _BYTES_PER_GB, 2)
            ram_used_gb = round(vm.used / _BYTES_PER_GB, 2)
            ram_percent = round(float(vm.percent), 1)

            jobscout_mb = round(jobscout_rss / _BYTES_PER_MB, 1)
            subproc_mb = round(subproc_rss / _BYTES_PER_MB, 1)

            payload: Dict[str, Any] = {
                "timestamp": time.time(),
                "ram": {
                    "used_gb": ram_used_gb,
                    "total_gb": ram_total_gb,
                    "percent": ram_percent,
                },
                "cpu": {
                    "percent": cpu_pct,
                },
                "jobscout": {
                    "pid": self._pid,
                    "ram_mb": jobscout_mb,
                    "ram_gb": round(jobscout_rss / _BYTES_PER_GB, 3),
                },
                "scrapers": {
                    "ram_mb": subproc_mb,
                    "ram_gb": round(subproc_rss / _BYTES_PER_GB, 3),
                    "process_count": subproc_count,
                    "active_workers": active_workers,
                },
            }

            self._cached_payload = payload
            self._cached_at = now
            return dict(payload)


system_monitor = SystemResourceMonitor(cache_ttl_seconds=1.5)
