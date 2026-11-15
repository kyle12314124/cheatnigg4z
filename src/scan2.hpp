#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "resolve.hpp"
#include "xrefs.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <unordered_map>
#include <unordered_set>
#include <vector>
#include <windows.h>

// Second pass. Phase 1 rebuilds the set of static slots the engine's code
// references, then inverts it into value -> slot. Phase 2 walks every
// entity-system candidate and, for each live entity, reports its designer name,
// health, team, origin, and whether a static slot points straight at it. The
// entity a static slot points at is the local player's - that is the anchor,
// proven by reference instead of by handle arithmetic.
namespace scan2 {

struct Row {
    int idx;
    std::uint64_t ent;
    std::uint64_t slot;      // static slot pointing at this entity, 0 if none
    char name[64];
    int hp;
    int team;
    Vec3 org;
};

inline bool name_of(Process& p, std::uint64_t obj, char* out, std::size_t n) {
    out[0] = 0;
    const std::uint64_t ident = p.read<std::uint64_t>(obj + 0x10);
    if (!xrefs::canonical(ident)) return false;
    for (std::size_t o = 0; o < 0xA0; o += 8) {
        const std::uint64_t s = p.read<std::uint64_t>(ident + o);
        if (!xrefs::canonical(s)) continue;
        char tmp[64]{};
        if (!p.read_raw(static_cast<std::uintptr_t>(s), tmp, 48)) continue;
        int good = 0;
        bool ok = true;
        for (int i = 0; i < 48; ++i) {
            const unsigned char c = static_cast<unsigned char>(tmp[i]);
            if (c == 0) break;
            if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                c == '_' || c == '.' || c == '-') { ++good; continue; }
            ok = false;
            break;
        }
        if (!ok || good < 3) continue;
        std::snprintf(out, n, "%s", tmp);
        return true;
    }
    return false;
}

} // namespace scan2

inline int run_scan2(const Offsets& off, std::uintptr_t listOff) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("scan2: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("scan2: no client.dll\n"); return 1; }

    const std::vector<resolve::Section> secs = resolve::sections(p, client);
    if (secs.empty()) { std::printf("scan2: no sections\n"); return 1; }

    // ---- phase 1: referenced static slots, inverted to value -> slot ----
    std::size_t textVa = 0, textSize = 0;
    for (const resolve::Section& s : secs) {
        if (s.va > 0x2000) continue;
        textVa = s.va;
        textSize = s.size;
        break;
    }
    if (!textSize) { std::printf("scan2: no .text\n"); return 1; }

    std::vector<std::uint8_t> code(textSize);
    if (!p.read_raw(client + textVa, code.data(), textSize)) { std::printf("scan2: no code\n"); return 1; }

    std::unordered_set<std::uintptr_t> slotSet;
    for (std::size_t i = 0; i + 7 <= textSize; ++i) {
        if (code[i] != 0x48 && code[i] != 0x4C) continue;
        if (code[i + 1] != 0x8B) continue;
        if ((code[i + 2] & 0xC7) != 0x05) continue;
        std::int32_t disp = 0;
        std::memcpy(&disp, &code[i + 3], 4);
        const std::int64_t t = static_cast<std::int64_t>(textVa + i + 7) + disp;
        if (t <= 0 || static_cast<std::uint64_t>(t) >= imageSize) continue;
        bool inData = false;
        for (const resolve::Section& s : secs) {
            if (s.va < 0x100000) continue;
            if (static_cast<std::uint64_t>(t) >= s.va &&
                static_cast<std::uint64_t>(t) + 8 <= static_cast<std::uint64_t>(s.va) + s.size) {
                inData = true;
                break;
            }
        }
        if (inData) slotSet.insert(client + t);
    }

    std::unordered_map<std::uint64_t, std::uintptr_t> byValue;
    byValue.reserve(slotSet.size() * 2);
    for (std::uintptr_t slot : slotSet) {
        const std::uint64_t v = p.read<std::uint64_t>(slot);
        if (!xrefs::canonical(v)) continue;
        if (v >= client && v < client + imageSize) continue;
        byValue.emplace(v, slot);
    }
    std::printf("scan2: %zu referenced slot(s), %zu distinct pointer value(s)\n",
                slotSet.size(), byValue.size());

    // ---- phase 2: entity walk ----
    const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
    if (!xrefs::canonical(list)) { std::printf("scan2: list null\n"); return 1; }
    std::printf("scan2: list 0x%llX  (client+0x%llX)\n",
                static_cast<unsigned long long>(list),
                static_cast<unsigned long long>(listOff));
    std::printf("  idx  entity         slot(client+)   hp team  name                              origin\n");

    int named = 0, live = 0;
    for (int idx = 0; idx < 4096; ++idx) {
        const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * (idx >> 9));
        if (!xrefs::canonical(chunk)) continue;
        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
        if (!xrefs::canonical(ent)) continue;
        const std::uint64_t vt = p.read<std::uint64_t>(ent);
        if (vt < client || vt >= client + imageSize) continue;

        char name[64]{};
        const bool hasName = scan2::name_of(p, ent, name, sizeof name);
        if (!hasName) continue;
        ++named;

        int hp = p.read<int>(ent + off.m_iHealth, -1);
        int team = p.read<int>(ent + off.m_iTeamNum, -1);
        const std::uint64_t sn = p.read<std::uint64_t>(ent + off.m_pGameSceneNode);
        Vec3 org{};
        if (xrefs::canonical(sn)) org = p.read<Vec3>(sn + off.snAbsOrigin);

        std::uintptr_t slot = 0;
        const auto it = byValue.find(ent);
        if (it != byValue.end()) slot = it->second;

        if (hp >= 0 && hp <= 100 && team >= 0 && team <= 4) ++live;

        std::printf("  %4d  0x%012llX  %s  %3d  %d   %-32s %.0f %.0f %.0f\n", idx,
                    static_cast<unsigned long long>(ent),
                    slot ? "        -   " : "            ",
                    hp, team, name, org.x, org.y, org.z);

        if (slot) {
            std::printf("        ^ referenced by client+0x%llX\n",
                        static_cast<unsigned long long>(slot - client));
        }
    }
    std::printf("scan2: %d named entit(ies), %d with sane hp/team\n", named, live);
    return 0;
}
