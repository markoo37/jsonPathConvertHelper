#!/usr/bin/env python3
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from threading import Timer
from typing import Any, Dict, List, Union

from watchdog.events import FileSystemEventHandler, FileSystemEvent
from watchdog.observers import Observer

JSONType = Union[Dict[str, Any], List[Any], str, int, float, bool, None]

# ---------- konverziók ----------
def convert_values_to_paths(data: JSONType, path: str = "") -> JSONType:
    if isinstance(data, dict):
        return {k: convert_values_to_paths(v, f"{path}.{k}" if path else k) for k, v in data.items()}
    elif isinstance(data, list):
        return [convert_values_to_paths(v, f"{path}[{i}]") for i, v in enumerate(data)]
    else:
        return path

def flatten(obj: JSONType, prefix: str = "", out: Dict[str, str] = None) -> Dict[str, str]:
    if out is None:
        out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else k
            flatten(v, p, out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            p = f"{prefix}[{i}]"
            flatten(v, p, out)
    else:
        out[prefix] = prefix
    return out

# ---------- IO segédek ----------
def write_json_if_changed(p: Path, data: JSONType) -> bool:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    new_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

    if p.exists():
        old = p.read_text("utf-8")
        old_hash = hashlib.sha256(old.encode("utf-8")).hexdigest()
        if new_hash == old_hash:
            return False

    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text + "\n", encoding="utf-8")
    return True

# ---------- útvonal-képzés ----------
def map_outfile(in_file: Path, in_root: Path, out_root: Path, in_suffix: str, out_suffix: str) -> Path:
    """
    Bemeneti fájl relatív útvonalát megtartjuk, csak gyökérmappát és végződést cserélünk.
    pl.:  /proj/i18n/hu/own-clinic.hu.json
       -> /proj/i18n/fr/own-clinic.fr.json
    """
    rel = in_file.relative_to(in_root)             # pl. hu/own-clinic.hu.json vagy own-clinic.hu.json
    name = rel.name
    if not name.endswith(in_suffix):
        raise ValueError(f"Input file name nem '{in_suffix}'-re végződik: {name}")
    new_name = name[: -len(in_suffix)] + out_suffix
    return (out_root / rel.parent / new_name).resolve()

# ---------- feldolgozás ----------
def process_file(in_file: Path, in_root: Path, out_root: Path, in_suffix: str, out_suffix: str, flatten_mode: bool) -> None:
    try:
        data = json.loads(in_file.read_text(encoding="utf-8"))
        transformed = flatten(data) if flatten_mode else convert_values_to_paths(data)
        out_file = map_outfile(in_file, in_root, out_root, in_suffix, out_suffix)
        changed = write_json_if_changed(out_file, transformed)
        if changed:
            print(f"[i18n-paths] updated: {out_file}")
    except Exception as e:
        print(f"[i18n-paths] ERROR processing {in_file}: {e}", file=sys.stderr)

def delete_outfile_for(in_file: Path, in_root: Path, out_root: Path, in_suffix: str, out_suffix: str) -> None:
    try:
        out_file = map_outfile(in_file, in_root, out_root, in_suffix, out_suffix)
        if out_file.exists():
            out_file.unlink()
            print(f"[i18n-paths] deleted: {out_file}")
    except Exception:
        # ha nem képezhető (nem in_suffix), csendben elengedjük
        pass

# ---------- watcher ----------
class DebouncedHandler(FileSystemEventHandler):
    def __init__(self, in_root: Path, out_root: Path, in_suffix: str, out_suffix: str, debounce_ms: int, flatten_mode: bool):
        super().__init__()
        self.in_root = in_root
        self.out_root = out_root
        self.in_suffix = in_suffix
        self.out_suffix = out_suffix
        self.flatten_mode = flatten_mode
        self.debounce = debounce_ms / 1000.0
        self._timers = {}  # path -> Timer

    def _is_target(self, p: Path) -> bool:
        if p.is_dir():
            return False
        # csak az in_root alatti fájlokat figyeljük, amik a megadott suffix-szal végződnek
        try:
            p.relative_to(self.in_root)
        except ValueError:
            return False
        return p.name.endswith(self.in_suffix)

    def _schedule(self, p: Path):
        p = p.resolve()
        t = self._timers.get(p)
        if t:
            t.cancel()
        from threading import Timer
        t = Timer(self.debounce, self._run, args=(p,))
        self._timers[p] = t
        t.start()

    def _run(self, p: Path):
        self._timers.pop(p, None)
        process_file(p, self.in_root, self.out_root, self.in_suffix, self.out_suffix, self.flatten_mode)

    def on_created(self, event: FileSystemEvent):
        p = Path(event.src_path)
        if self._is_target(p):
            self._schedule(p)

    def on_modified(self, event: FileSystemEvent):
        p = Path(event.src_path)
        if self._is_target(p):
            self._schedule(p)

    def on_moved(self, event: FileSystemEvent):
        p = Path(event.dest_path)
        if self._is_target(p):
            self._schedule(p)

    def on_deleted(self, event: FileSystemEvent):
        p = Path(event.src_path)
        if p.name.endswith(self.in_suffix):
            delete_outfile_for(p, self.in_root, self.out_root, self.in_suffix, self.out_suffix)

# ---------- initial build ----------
def initial_build(in_root: Path, out_root: Path, in_suffix: str, out_suffix: str, flatten_mode: bool) -> None:
    for p in in_root.rglob(f"*{in_suffix}"):
        process_file(p, in_root, out_root, in_suffix, out_suffix, flatten_mode)

# ---------- CLI ----------
def main():
    ap = argparse.ArgumentParser(description="i18n kulcs-útvonal generátor watcher (külön in/out mappa és suffix)")
    ap.add_argument("--in-root", required=True, help="Bemeneti gyökérmappa (ahol a forrás hu JSON-ok vannak)")
    ap.add_argument("--out-root", required=True, help="Kimeneti gyökérmappa (ahova az eredmény kerül)")
    ap.add_argument("--in-suffix", default="hu.json", help="Bemeneti fájlvégződés (alap: hu.json)")
    ap.add_argument("--out-suffix", default="fr.json", help="Kimeneti fájlvégződés (alap: fr.json)")
    ap.add_argument("--flatten", action="store_true", help="Lapított (egyszintű) kimenet")
    ap.add_argument("--build-only", action="store_true", help="Csak egyszeri generálás (watch nélkül)")
    ap.add_argument("--debounce-ms", type=int, default=150, help="Debounce ablak ms (alap: 150)")
    args = ap.parse_args()

    in_root = Path(args.in_root).resolve()
    out_root = Path(args.out_root).resolve()
    if not in_root.exists():
        print(f"in-root nem létezik: {in_root}", file=sys.stderr)
        sys.exit(1)
    out_root.mkdir(parents=True, exist_ok=True)

    print(f"[i18n-paths] initial build\n  in : {in_root}\n  out: {out_root}\n  map: *{args.in_suffix} -> *{args.out_suffix}\n  flatten={args.flatten}")
    initial_build(in_root, out_root, args.in_suffix, args.out_suffix, args.flatten)

    if args.build_only:
        print("[i18n-paths] build done")
        return

    print("[i18n-paths] watching ... (Ctrl+C kilép)")
    handler = DebouncedHandler(in_root, out_root, args.in_suffix, args.out_suffix, args.debounce_ms, args.flatten)
    observer = Observer()
    # csak a bemeneti gyökeret figyeljük, a kimenetit nem, hogy ne legyen loop
    observer.schedule(handler, str(in_root), recursive=True)
    observer.start()
    try:
        while True:
            time.sleep(0.25)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()

if __name__ == "__main__":
    main()
