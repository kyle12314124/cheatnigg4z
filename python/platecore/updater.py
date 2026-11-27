"""Automatic offsets.cfg refresh from the public a2x dump.

The overlay already validates anchor candidates at runtime, so this module only
keeps the candidate lists fed: fetch the current dump, map its field names onto
the keys this build reads, prepend the fresh values, keep the old ones as
fallbacks. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import urllib.error
import urllib.request

TTL = 30 * 60.0
TIMEOUT = 6.0
DEADLINE = 10.0
MAX_BYTES = 8 * 1024 * 1024
CACHE_DIR = "_offsets_cache"
MAX_CANDIDATES = 4
USER_AGENT = "ELYYYKKK-offset-updater/1.0"

SOURCES = (
    {
        "name": "a2x/cs2-dumper",
        "schema": ("https://raw.githubusercontent.com/a2x/cs2-dumper/"
                   "main/output/client_dll.json"),
        "offsets": ("https://raw.githubusercontent.com/a2x/cs2-dumper/"
                    "main/output/offsets.json"),
    },
    {
        "name": "a2x/cs2-dumper (jsdelivr)",
        "schema": ("https://cdn.jsdelivr.net/gh/a2x/cs2-dumper@main/"
                   "output/client_dll.json"),
        "offsets": ("https://cdn.jsdelivr.net/gh/a2x/cs2-dumper@main/"
                    "output/offsets.json"),
    },
)

ANCHOR_MAP = {
    "dwEntityList": ("dwEntityList",),
    "dwLocalPlayerController": ("dwLocalPlayerController",),
    "dwLocalPlayerPawn": ("dwLocalPlayerPawn",),
    "dwViewMatrix": ("dwViewMatrix",),
    "dwGameRules": ("dwGameRules",),
    "dwGlobalVars": ("dwGlobalVars",),
    "dwSensitivity": ("dwSensitivity",),
    "dwPlantedC4": ("dwPlantedC4",),
    "dwHighestEntityIndex": ("dwGameEntitySystem_highestEntityIndex",
                             "dwHighestEntityIndex"),
    "dwSensitivity_sensitivity": ("dwSensitivity_sensitivity",),
    "dwViewAngles": ("dwViewAngles",),
    "dwCSGOInput": ("dwCSGOInput",),
    "dwPrediction": ("dwPrediction",),
    "dwWeaponC4": ("dwWeaponC4",),
    "dwGlowManager": ("dwGlowManager",),
    "dwViewRender": ("dwViewRender",),
}

FIELD_MAP = (
    ("m_pGameSceneNode", "m_pGameSceneNode", ("C_BaseEntity",)),
    ("m_iMaxHealth", "m_iMaxHealth", ("C_BaseEntity",)),
    ("m_iHealth", "m_iHealth", ("C_BaseEntity",)),
    ("m_lifeState", "m_lifeState", ("C_BaseEntity",)),
    ("m_iTeamNum", "m_iTeamNum", ("C_BaseEntity",)),
    ("m_fFlags", "m_fFlags", ("C_BaseEntity",)),
    ("m_vecVelocity", "m_vecVelocity", ("C_BaseEntity",)),
    ("m_vecViewOffset", "m_vecViewOffset", ("C_BaseModelEntity",)),
    ("m_pWeaponServices", "m_pWeaponServices", ("C_BasePlayerPawn",)),
    ("m_pItemServices", "m_pItemServices", ("C_BasePlayerPawn",)),
    ("m_hActiveWeapon", "m_hActiveWeapon", ("CPlayer_WeaponServices",)),
    ("m_flNextAttack", "m_flNextAttack", ("CCSPlayer_WeaponServices",)),
    ("m_angEyeAngles", "m_angEyeAngles", ("C_CSPlayerPawn",)),
    ("m_iShotsFired", "m_iShotsFired", ("C_CSPlayerPawn",)),
    ("m_pAimPunchServices", "m_pAimPunchServices", ("C_CSPlayerPawn",)),
    ("m_pBulletServices", "m_pBulletServices", ("C_CSPlayerPawn",)),
    ("m_totalHitsOnServer", "m_totalHitsOnServer",
     ("CCSPlayer_BulletServices",)),
    ("m_entitySpottedState", "m_entitySpottedState", ("C_CSPlayerPawn",)),
    ("m_ArmorValue", "m_ArmorValue", ("C_CSPlayerPawn",)),
    ("m_bIsScoped", "m_bIsScoped", ("C_CSPlayerPawn",)),
    ("m_bIsDefusing", "m_bIsDefusing", ("C_CSPlayerPawn",)),
    ("m_iClip1", "m_iClip1", ("C_BasePlayerWeapon", "C_CSWeaponBase")),
    ("m_hObserverTarget", "m_hObserverTarget",
     ("C_BasePlayerPawn", "C_CSPlayerPawn")),
    ("m_hObserverPawn", "m_hObserverPawn",
     ("CCSPlayerController", "CBasePlayerController")),
    ("m_AttributeManager", "m_AttributeManager", ("C_EconEntity",)),
    ("m_Item", "m_Item", ("C_AttributeContainer",)),
    ("m_iItemDefinitionIndex", "m_iItemDefinitionIndex",
     ("C_EconItemView",)),
    ("m_flFlashMaxAlpha", "m_flFlashMaxAlpha", ("C_CSPlayerPawnBase",)),
    ("m_flFlashDuration", "m_flFlashDuration", ("C_CSPlayerPawnBase",)),
    ("m_bHasHelmet", "m_bHasHelmet", ("CCSPlayer_ItemServices",)),
    ("m_bHasDefuser", "m_bHasDefuser", ("CCSPlayer_ItemServices",)),
    ("m_iAccount", "m_iAccount",
     ("CCSPlayerController_InGameMoneyServices",)),
    ("snAbsOrigin", "m_vecAbsOrigin", ("CGameSceneNode",)),
    ("snDormant", "m_bDormant", ("CGameSceneNode",)),
    ("snModelState", "m_modelState", ("CSkeletonInstance",
                                      "CGameSceneNode")),
    ("m_bDormant", "m_bDormant", ("CGameSceneNode",)),
    ("m_hPlayerPawn", "m_hPlayerPawn", ("CCSPlayerController",
                                       "CBasePlayerController")),
    ("m_sSanitizedPlayerName", "m_sSanitizedPlayerName",
     ("CCSPlayerController", "CBasePlayerController")),
    ("vecPunchAngle", "m_predictableBaseAngle",
     ("CCSPlayer_AimPunchServices",)),
    ("vecPunchAngleVel", "m_predictableBaseAngleVel",
     ("CCSPlayer_AimPunchServices",)),
    ("spotted_bSpotted", "m_bSpotted", ("EntitySpottedState_t",)),
    ("spotted_bSpottedByMask", "m_bSpottedByMask",
     ("EntitySpottedState_t",)),
    ("m_flC4Blow", "m_flC4Blow", ("C_PlantedC4",)),
    ("m_flTimerLength", "m_flTimerLength", ("C_PlantedC4",)),
    ("m_flDefuseCountDown", "m_flDefuseCountDown", ("C_PlantedC4",)),
    ("m_bBombDefused", "m_bBombDefused", ("C_PlantedC4",)),
    ("m_bBeingDefused", "m_bBeingDefused", ("C_PlantedC4",)),
)

REQUIRED = (
    "dwEntityList", "dwLocalPlayerPawn", "dwViewMatrix",
    "m_iHealth", "m_iTeamNum", "m_pGameSceneNode",
    "m_vecViewOffset", "m_hPlayerPawn", "m_sSanitizedPlayerName",
    "snAbsOrigin",
)

STRUCTURAL = frozenset({
    "entChunkBase", "entChunkShift", "entChunkStride", "entChunkMask",
    "entStride", "snBoneArray", "boneStride", "bonePos",
    "m_pClippingWeapon", "m_iPawnHealth", "m_iTeamNumCtrl",
})


class UpdateResult:
    def __init__(self):
        self.ok = False
        self.changed = []
        self.missing = []
        self.source = ""
        self.path = ""
        self.cached = False
        self.error = ""


def offsets_paths(here: str) -> list:
    out = []
    for cand in (os.path.join(here, "offsets.cfg"),
                 os.path.normpath(os.path.join(here, os.pardir,
                                               "offsets.cfg"))):
        if os.path.exists(cand) and cand not in out:
            out.append(cand)
    if not out:
        out.append(os.path.join(here, "offsets.cfg"))
    return out


def _cache_dir(here: str) -> str:
    path = os.path.join(here, CACHE_DIR)
    try:
        os.makedirs(path, exist_ok=True)
        return path
    except OSError:
        path = os.path.join(tempfile.gettempdir(), "plate_offsets_cache")
        os.makedirs(path, exist_ok=True)
        return path


def _slug(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def _read_bytes(path: str):
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def _write_bytes(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


def _fetch(url: str, cache: str, timeout: float):
    body_path = os.path.join(cache, _slug(url) + ".json")
    etag_path = os.path.join(cache, _slug(url) + ".etag")

    etag = None
    try:
        with open(etag_path, "r", encoding="utf-8") as handle:
            etag = handle.read().strip() or None
    except OSError:
        pass

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    request = urllib.request.Request(url, headers=headers)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("response larger than %d bytes" % MAX_BYTES)
            _write_bytes(body_path, data)
            fresh = response.headers.get("ETag")
            if fresh:
                try:
                    with open(etag_path, "w", encoding="utf-8") as handle:
                        handle.write(fresh)
                except OSError:
                    pass
            return data, None
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            cached = _read_bytes(body_path)
            if cached is not None:
                return cached, "not modified"
            return None, "304 without a cached body"
        cached = _read_bytes(body_path)
        if cached is not None:
            return cached, "http %d, cached dump" % exc.code
        return None, "http %d" % exc.code
    except Exception as exc:
        cached = _read_bytes(body_path)
        if cached is not None:
            return cached, "%s, cached dump" % type(exc).__name__
        return None, "%s: %s" % (type(exc).__name__, exc)


def _as_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return None
    if isinstance(value, dict):
        for key in ("value", "offset"):
            if key in value:
                got = _as_int(value[key])
                if got is not None:
                    return got
    return None


def _classes(document) -> dict:
    classes = {}

    def walk(node):
        if isinstance(node, dict):
            block = node.get("classes")
            if isinstance(block, dict):
                for name, body in block.items():
                    fields = body.get("fields") if isinstance(body, dict) else None
                    if not isinstance(fields, dict):
                        continue
                    bucket = classes.setdefault(name, {})
                    for field, raw in fields.items():
                        number = _as_int(raw)
                        if number is not None:
                            bucket.setdefault(field, number)
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(document)
    return classes


def _flat(document) -> dict:
    out = {}

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                number = _as_int(value)
                if number is not None:
                    out.setdefault(key, number)
                else:
                    walk(value)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(document)
    return out


def _resolve(schema_document, offsets_document) -> dict:
    classes = _classes(schema_document)
    flat = _flat(offsets_document)
    for key, value in _flat(schema_document).items():
        if key.startswith("dw"):
            flat.setdefault(key, value)

    values = {}
    for key, names in ANCHOR_MAP.items():
        for name in names:
            number = flat.get(name)
            if number and 0 < number < 0x4000000:
                values[key] = number
                break

    for key, field, preferred in FIELD_MAP:
        number = None
        for class_name in preferred:
            number = classes.get(class_name, {}).get(field)
            if number is not None:
                break
        if number is None:
            for fields in classes.values():
                if field in fields:
                    number = fields[field]
                    break
        if number is not None and 0 < number < 0x10000:
            values[key] = number

    for key in STRUCTURAL:
        values.pop(key, None)
    return values


def _merge_text(text: str, values: dict):
    changed = []
    seen = set()
    out = []

    for line in text.splitlines(keepends=True):
        newline = ""
        body = line
        if body.endswith("\r\n"):
            body, newline = body[:-2], "\r\n"
        elif body.endswith("\n"):
            body, newline = body[:-1], "\n"

        code, marker, comment = body.partition("#")
        stripped = code.strip()
        if not stripped:
            out.append(line)
            continue

        parts = stripped.split(None, 1)
        key = parts[0]
        if key not in values or len(parts) < 2:
            out.append(line)
            continue

        old = []
        for token in parts[1].replace(",", " ").split():
            try:
                old.append(int(token, 16))
            except ValueError:
                continue
        if not old:
            out.append(line)
            continue

        seen.add(key)
        fresh = values[key]
        candidates = [fresh] + [value for value in old if value != fresh]
        candidates = candidates[:MAX_CANDIDATES]
        if candidates == old:
            out.append(line)
            continue

        changed.append((key, old[0], fresh))
        rendered = ", ".join("%X" % value for value in candidates)
        suffix = ("  #" + comment) if marker else ""
        out.append("%s %s%s%s" % (key, rendered, suffix, newline))

    added = [key for key in values if key not in seen]
    if added:
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += "\n"
        out.append("\n# --- added by the offset updater ---\n")
        for key in added:
            out.append("%s %X\n" % (key, values[key]))

    return "".join(out), changed, added


def _write(path: str, text: str, cache: str, backup: bool) -> bool:
    current = None
    try:
        with open(path, "rb") as handle:
            current = handle.read().decode("utf-8", "replace")
    except OSError:
        pass
    if current == text:
        return False

    if backup and current is not None:
        try:
            with open(os.path.join(cache, "offsets.cfg.bak"), "w",
                      encoding="utf-8", newline="") as handle:
                handle.write(current)
        except OSError:
            pass

    tmp = path + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(text.encode("utf-8"))
    os.replace(tmp, path)
    return True


def _read_meta(cache: str) -> dict:
    try:
        with open(os.path.join(cache, "meta.json"), "r",
                  encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_meta(cache: str, source: str) -> None:
    try:
        with open(os.path.join(cache, "meta.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({"fetched": time.time(), "source": source}, handle)
    except OSError:
        pass


def update_offsets(here: str, force: bool = True) -> UpdateResult:
    result = UpdateResult()
    paths = offsets_paths(here)
    result.path = paths[0]
    cache = _cache_dir(here)

    if not force:
        meta = _read_meta(cache)
        if time.time() - float(meta.get("fetched", 0) or 0) < TTL:
            result.ok = True
            result.source = str(meta.get("source", "cache"))
            result.cached = True
            return result

    values = None
    errors = []
    deadline = time.monotonic() + DEADLINE

    for source in SOURCES:
        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            errors.append("deadline reached")
            break
        schema_data, schema_note = _fetch(source["schema"], cache,
                                          min(TIMEOUT, remaining))
        remaining = deadline - time.monotonic()
        if schema_data is None or remaining <= 0.5:
            errors.append("%s: %s" % (source["name"],
                                      schema_note or "deadline reached"))
            continue
        offsets_data, offsets_note = _fetch(source["offsets"], cache,
                                            min(TIMEOUT, remaining))
        if offsets_data is None:
            errors.append("%s: %s" % (source["name"], offsets_note))
            continue
        try:
            schema_document = json.loads(schema_data.decode("utf-8-sig"))
            offsets_document = json.loads(offsets_data.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            errors.append("%s: dump is not JSON" % source["name"])
            continue

        candidate = _resolve(schema_document, offsets_document)
        absent = [key for key in REQUIRED if key not in candidate]
        if absent:
            errors.append("%s: dump missing %s"
                          % (source["name"], ", ".join(absent)))
            continue

        values = candidate
        result.source = source["name"]
        result.cached = bool(schema_note or offsets_note)
        break

    if values is None:
        result.error = "; ".join(errors) or "no source reachable"
        return result

    wrote = 0
    for path in paths:
        try:
            with open(path, "rb") as handle:
                text = handle.read().decode("utf-8", "replace")
        except OSError as exc:
            errors.append("%s: %s" % (path, exc))
            continue
        merged, changed, added = _merge_text(text, values)
        if path == paths[0]:
            result.changed = changed
            result.missing = added
        try:
            _write(path, merged, cache, path == paths[0])
        except OSError as exc:
            errors.append("%s: %s" % (path, exc))
            continue
        wrote += 1

    if not wrote:
        result.error = "; ".join(errors) or "offsets.cfg is not writable"
        return result

    result.ok = True
    _write_meta(cache, result.source)
    return result


def maybe_update(here: str):
    cache = _cache_dir(here)
    meta = _read_meta(cache)
    if time.time() - float(meta.get("fetched", 0) or 0) < TTL:
        return None
    result = update_offsets(here, force=False)
    if not result.ok:
        return ("offsets: web refresh failed (%s) - using offsets.cfg as it is"
                % result.error)
    if result.changed:
        return ("offsets: %d key(s) refreshed from %s"
                % (len(result.changed), result.source))
    return None


def report(result: UpdateResult) -> bool:
    if not result.ok:
        print("  offsets: update failed - %s" % result.error)
        return False
    print("  offsets  %s" % result.path)
    print("  source   %s%s" % (result.source,
                               " (cached dump)" if result.cached else ""))
    if result.changed:
        print("  updated  %d key(s)" % len(result.changed))
        for key, old, new in result.changed:
            print("    %-26s 0x%X -> 0x%X" % (key, old, new))
    else:
        print("  updated  0 key(s) - already current")
    if result.missing:
        print("  added    %s" % ", ".join(result.missing))
    return True
