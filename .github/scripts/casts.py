#!/usr/bin/env python3
"""Game cast lists on the public download site (docs/release/CASTS.md).

One tool for both places the lists change:
- this repo's scripts/publish-cast.sh (the maintainer uploads files from the app's export);
- the download repo's GitHub Action (.github/workflows/casts.yml), where players propose
  characters in pull requests: `check` on the pull request, `build` once it is merged.

  casts.py add   <casts dir> <file>...   check, clean and put files in (one per game)
  casts.py check <casts dir> [--base <casts dir before>]
                                         check every file the way the app imports it; with
                                         --base, list what a pull request adds, changes, removes
  casts.py build <casts dir>             clean every file, raise the revision of each game whose
                                         characters changed, rebuild index.json and README.md

Every file is checked against the app's own rules (docs/app/CAST.md) and cleaned the way the
app reads it. The app downloads a game's list when index.json names a newer revision than it
holds, so the revision is the tool's, never written by hand: it comes from index.json.
"""
import datetime
import hashlib
import json
import os
import re
import sys

GENDERS = {"Male", "Female"}
AGES = {"Child", "Teen", "Adult", "Elder"}
MAX_MEMBERS, MAX_NAME, MAX_ALIASES, MAX_IDS = 400, 40, 6, 8
SUFFIX = ".livex-cast.json"
TODAY = datetime.date.today().isoformat()


class Bad(Exception):
    pass


def slug(game):
    s = re.sub(r"[^A-Za-z0-9]+", "-", game).strip("-")
    return s or "game"


def clean(raw, notes):
    """The cast as the app reads it; [Bad] when the app would refuse the file."""
    try:
        d = json.loads(raw)
    except Exception as e:
        raise Bad(f"not JSON ({e})")
    if not isinstance(d, dict):
        raise Bad("not a cast file (the top is not an object)")
    fmt = d.get("format")
    if fmt not in (None, "livex-cast"):
        raise Bad(f'format is "{fmt}", not "livex-cast"')
    if fmt is None:
        notes.append('no "format" (the app would refuse it): added')
    game = str(d.get("game") or "").strip()
    if not game:
        raise Bad('no "game": the site lists casts by game')
    members = d.get("members")
    if not isinstance(members, list) or not members:
        raise Bad('no "members"')
    if len(members) > MAX_MEMBERS:
        raise Bad(f"{len(members)} members, the app takes at most {MAX_MEMBERS}")
    kept, seen, dropped = [], set(), []
    for i, m in enumerate(members):
        if not isinstance(m, dict):
            raise Bad(f"member {i + 1} is not an object")
        name = str(m.get("name") or "").strip()
        if not name:
            raise Bad(f"member {i + 1} has no name")
        if len(name) > MAX_NAME:
            raise Bad(f'"{name}" is longer than {MAX_NAME} characters')
        if name.lower() in seen:
            dropped.append(f"{name} (twice)")
            continue
        seen.add(name.lower())
        c = {"name": name}
        local = str(m.get("local") or "").strip()
        if len(local) > MAX_NAME:
            raise Bad(f'"{name}": the shown name is longer than {MAX_NAME} characters')
        if local:
            c["local"] = local
        g = m.get("gender")
        if g in GENDERS:
            c["gender"] = g
        elif g not in (None, "", "Unknown"):
            dropped.append(f"{name} gender {g!r}")
        a = m.get("age")
        if a in AGES:
            c["age"] = a
        elif a not in (None, "", "Unknown"):
            dropped.append(f"{name} age {a!r}")
        aliases = [str(x).strip() for x in (m.get("aliases") or []) if str(x).strip()]
        if len(aliases) > MAX_ALIASES:
            raise Bad(f'"{name}" has {len(aliases)} aliases, the app takes at most {MAX_ALIASES}')
        if any(len(x) > MAX_NAME for x in aliases):
            raise Bad(f'"{name}" has an alias longer than {MAX_NAME} characters')
        if aliases:
            c["aliases"] = aliases
        if m.get("bare") is False:
            c["bare"] = False
        kept.append(c)
    if dropped:
        notes.append("left out: " + "; ".join(dropped))
    ids = [str(x).strip() for x in (d.get("gameIds") or []) if str(x).strip()][:MAX_IDS]
    cast = {"format": "livex-cast", "version": 1, "game": game}
    if ids:
        cast["gameIds"] = ids
    cast["members"] = kept
    return cast


def content(cast):
    """What a revision counts: the game, its catalog ids and its characters."""
    key = {"game": cast["game"], "gameIds": cast.get("gameIds", []), "members": cast["members"]}
    return hashlib.sha256(json.dumps(key, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def text_of(cast):
    return json.dumps(cast, ensure_ascii=False, indent=2) + "\n"


def read_index(casts_dir):
    try:
        return {e["file"]: e for e in json.load(open(os.path.join(casts_dir, "index.json"), encoding="utf-8"))["casts"]}
    except Exception:
        return {}


def files_in(casts_dir):
    if not os.path.isdir(casts_dir):
        return []
    return sorted(n for n in os.listdir(casts_dir) if n.endswith(SUFFIX))


def load(path, notes):
    return clean(open(path, encoding="utf-8-sig").read(), notes)


def cmd_add(casts_dir, paths):
    os.makedirs(casts_dir, exist_ok=True)
    for path in paths:
        notes = []
        try:
            cast = load(path, notes)
        except Bad as e:
            sys.exit(f"error: {path}: {e}")
        for n in notes:
            print(f"   {os.path.basename(path)}: {n}")
        name = slug(cast["game"]) + SUFFIX
        target = os.path.join(casts_dir, name)
        before = None
        if os.path.exists(target):
            try:
                before = load(target, [])
            except Bad:
                pass
        # The file on the site may carry catalog ids the export does not know.
        if before and "gameIds" not in cast and before.get("gameIds"):
            cast = {**cast, "gameIds": before["gameIds"]}
            cast = {k: cast[k] for k in ("format", "version", "game", "gameIds", "members")}
        if before is not None and content(before) == content(cast):
            print(f"== {cast['game']}: {len(cast['members'])} characters, already up as {name}")
            continue
        open(target, "w", encoding="utf-8").write(text_of(cast))
        print(f"== {cast['game']}: {len(cast['members'])} characters -> casts/{name} ({'updated' if before else 'new'})")


def names(cast):
    return {m["name"].lower(): m for m in cast["members"]}


def cmd_check(casts_dir, base_dir):
    failed = False
    summary = []
    games = {}
    for name in files_in(casts_dir):
        notes = []
        try:
            cast = load(os.path.join(casts_dir, name), notes)
        except Bad as e:
            print(f"::error file=casts/{name}::{e}")
            summary.append(f"- ❌ `{name}`: {e}")
            failed = True
            continue
        expected = slug(cast["game"]) + SUFFIX
        if expected != name:
            print(f"::error file=casts/{name}::the file of \"{cast['game']}\" must be named {expected}")
            summary.append(f"- ❌ `{name}`: ต้องชื่อ `{expected}` (ตามช่อง game)")
            failed = True
        if cast["game"].lower() in games:
            print(f"::error file=casts/{name}::\"{cast['game']}\" is also in {games[cast['game'].lower()]}")
            failed = True
        games[cast["game"].lower()] = name
        for n in notes:
            print(f"::warning file=casts/{name}::{n}")
            summary.append(f"- ⚠️ `{name}`: {n} (แก้ให้เองตอน merge)")
        if base_dir is None:
            continue
        base_path = os.path.join(base_dir, name)
        try:
            before = load(base_path, []) if os.path.exists(base_path) else None
        except Bad:
            before = None
        if before is not None and content(before) == content(cast):
            continue
        old, new = (names(before) if before else {}), names(cast)
        added = [new[k]["name"] for k in new if k not in old]
        removed = [old[k]["name"] for k in old if k not in new]
        changed = [new[k]["name"] for k in new if k in old and new[k] != old[k]]
        line = f"- **{cast['game']}** ({len(cast['members'])} ตัว{', เกมใหม่' if before is None else ''})"
        if added:
            line += "\n  - เพิ่ม: " + ", ".join(added)
        if changed:
            line += "\n  - แก้: " + ", ".join(changed)
        if removed:
            line += "\n  - ⚠️ ลบออก: " + ", ".join(removed)
        summary.append(line)
    if base_dir is not None:
        for name in files_in(base_dir):
            if not os.path.exists(os.path.join(casts_dir, name)):
                summary.append(f"- ⚠️ ลบไฟล์ `{name}` ทั้งไฟล์")
    report = "\n".join(summary) or "- ไม่มีรายชื่อที่เปลี่ยน"
    print(report)
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write("## รายชื่อตัวละครที่เปลี่ยน\n\n" + report + "\n")
    if failed:
        sys.exit(1)


def cmd_build(casts_dir):
    old = read_index(casts_dir)
    entries = []
    for name in files_in(casts_dir):
        notes = []
        path = os.path.join(casts_dir, name)
        try:
            cast = load(path, notes)
        except Bad as e:
            sys.exit(f"error: casts/{name}: {e}")
        for n in notes:
            print(f"   {name}: {n}")
        was = old.get(name, {})
        digest = content(cast)
        if was.get("content") == digest:
            revision, updated = was.get("revision", 1), was.get("updated", TODAY)
        elif "content" not in was and was:
            # An index from before revisions: this list is its first.
            revision, updated = 1, was.get("updated", TODAY)
        else:
            revision, updated = was.get("revision", 0) + 1, TODAY
            print(f"== {cast['game']}: revision {revision}")
        cast["revision"] = revision
        text = text_of(cast)
        if open(path, encoding="utf-8").read() != text:
            open(path, "w", encoding="utf-8").write(text)
        entries.append({
            "game": cast["game"],
            "file": name,
            "characters": len(cast["members"]),
            "updated": updated,
            "revision": revision,
            "gameIds": cast.get("gameIds", []),
            "content": digest,
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
        })
    entries.sort(key=lambda e: e["game"].lower())
    open(os.path.join(casts_dir, "index.json"), "w", encoding="utf-8").write(
        json.dumps({"format": "livex-cast-index", "version": 1, "casts": entries}, ensure_ascii=False, indent=2) + "\n")
    open(os.path.join(casts_dir, "README.md"), "w", encoding="utf-8").write(readme(entries))


def readme(entries):
    rows = "\n".join(
        f"| {e['game']} | {e['characters']} | {e['revision']} | {e['updated']} | [{e['file']}]({e['file']}) |" for e in entries)
    return f"""# รายชื่อตัวละคร (Game cast) สำหรับ LiveX

ไฟล์รายชื่อตัวละครของแต่ละเกม แอป LiveX รู้ว่าใครพูด โชว์ชื่อไทย และแปลสรรพนามกับคำลงท้ายตามเพศและอายุของตัวละคร

- **แอปโหลดให้เอง:** เปิดเกมที่มีรายชื่อในตารางนี้ แอปจะเด้งถามให้โหลด และอัปเดตเองเมื่อรายชื่อที่นี่เปลี่ยน ตัวที่คุณแก้เองในแอปไม่ถูกทับ
- ดาวน์โหลดเอง: หน้า [LiveX ดาวน์โหลด](https://redevrx.github.io/livex-game-translate/#casts)
- วิธีใช้: [คู่มือ LiveX](https://redevrx.com/products/livex/guide)

| เกม | ตัวละคร | รุ่น | อัปเดต | ไฟล์ |
|---|---|---|---|---|
{rows}

## ช่วยเพิ่มตัวละครที่ขาด

**มีบัญชี GitHub:** กดชื่อไฟล์ของเกม → ไอคอนดินสอ (Edit) → เพิ่มหรือแก้ตัวละคร → **Propose changes** → **Create pull request**
หรือกด "เสนอตัวละครที่ขาด" ในหน้าตัวละครของแอป ระบบตรวจไฟล์ให้ใน pull request เลย ผ่านแล้วผู้ดูแลกด merge ผู้เล่นทุกคนได้รายชื่อใหม่เอง

```json
{{ "name": "Jason Duval", "local": "เจสัน", "gender": "Male", "age": "Adult", "aliases": ["Jason"] }}
```

- `name` ชื่ออังกฤษตามที่ขึ้นบนซับ (ไม่เกิน 40 ตัวอักษร) · `local` ชื่อที่จะโชว์
- `gender`: `Male` / `Female` · `age`: `Child` / `Teen` / `Adult` / `Elder` (ตัวพิมพ์ใหญ่ต้องตรง)
- `aliases` ชื่ออื่นที่เกมใช้เรียก ไม่เกิน 6 ชื่อ · `"bare": false` สำหรับชื่อที่เป็นคำทั่วไป เช่น Stranger
- ไม่ต้องแก้ `revision`, `index.json`, `README.md`: ระบบทำให้หลัง merge
- เกมใหม่: สร้างไฟล์ `ชื่อเกม-แบบนี้{SUFFIX}` (ตัวอักษรอังกฤษกับตัวเลข คั่นด้วย `-`)

**ไม่มีบัญชีหรือไม่อยากแก้ไฟล์:** [กรอกฟอร์มขอเพิ่มตัวละคร](https://github.com/redevrx/livex-game-translate/issues/new?template=cast.yml)

Cast lists for LiveX. The app offers a game's list when you play it and keeps it updated. Missing a character? Edit the game's file and open a pull request, or use the request form.
"""


def main(argv):
    if len(argv) < 3:
        sys.exit(__doc__)
    cmd, casts_dir, rest = argv[1], argv[2], argv[3:]
    if cmd == "add" and rest:
        cmd_add(casts_dir, rest)
    elif cmd == "check":
        base = rest[1] if len(rest) == 2 and rest[0] == "--base" else None
        cmd_check(casts_dir, base)
    elif cmd == "build" and not rest:
        cmd_build(casts_dir)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
