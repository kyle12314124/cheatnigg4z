#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "resolve.hpp"
#include "xrefs.hpp"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <unordered_map>
#include <unordered_set>
#include <vector>
#include <windows.h>

// Live anchor watcher.
//
// Loops until a local player exists, then prints the three anchors. Nothing is
// assumed: the entity list is walked by structure, the local player is the
// entity a static code-referenced slot points at, and the view matrix is the
// referenced float[16] whose projection puts that player's eye at screen centre.
namespace watch {

struct Slot { std::uintptr_t field; };

inline bool canonical(std::uint64_t p) {
    return p > 0x10000ull && p < 0x00007FFFFFFFFFFFull && (p & 7ull) == 0ull;
}

inline bool name_of(Process& p, std::uint64_t obj, char* out, std::size_t n) {
    out[0] = 0;
    const std::uint64_t ident = p.read<std::uint64_t>(obj + 0x10);
    if (!canonical(ident)) return false;
    for (std::size_t o = 0; o < 0xA0; o += 8) {
        const std::uint64_t s = p.read<std::uint64_t>(ident + o);
        if (!canonical(s)) continue;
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

// Collect every static slot client.dll's code reads with `mov reg,[rip+d32]`.
inline std::vector<std::uintptr_t> collect_slots(Process& p, std::uintptr_t client,
                                                const std::vector<resolve::Section>& secs) {
    std::vector<std::uintptr_t> out;
    std::size_t textVa = 0, textSize = 0;
    for (const resolve::Section& s : secs) {
        if (s.va > 0x2000) continue;
        textVa = s.va;
        textSize = s.size;
        break;
    }
    if (!textSize) return out;

    std::vector<std::uint8_t> code(textSize);
    if (!p.read_raw(client + textVa, code.data(), textSize)) return out;

    std::unordered_set<std::uintptr_t> uniq;
    for (std::size_t i = 0; i + 7 <= textSize; ++i) {
        if (code[i] != 0x48 && code[i] != 0x4C) continue;
        if (code[i + 1] != 0x8B) continue;
        if ((code[i + 2] & 0xC7) != 0x05) continue;
        std::int32_t d = 0;
        std::memcpy(&d, &code[i + 3], 4);
        const std::int64_t t = static_cast<std::int64_t>(textVa + i + 7) + d;
        if (t <= 0) continue;
        bool inData = false;
        for (const resolve::Section& s : secs) {
            if (s.va < 0x100000) continue;
            if (static_cast<std::uint64_t>(t) >= s.va &&
                static_cast<std::uint64_t>(t) + 8 <= static_cast<std::uint64_t>(s.va) + s.size) {
                inData = true;
                break;
            }
        }
        if (inData && uniq.insert(client + t).second) out.push_back(client + t);
    }
    return out;
}

struct Pawn {
    int idx = 0;
    std::uint64_t ent = 0;
    int hp = 0;
    int team = 0;
    Vec3 org{};
};

} // namespace watch

inline int run_watch(const Offsets& off, std::uintptr_t listOff, int seconds) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("watch: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("watch: no client.dll\n"); return 1; }

    const std::vector<resolve::Section> secs = resolve::sections(p, client);
    if (secs.empty()) { std::printf("watch: no sections\n"); return 1; }

    std::printf("watch: collecting referenced slots...\n");
    const std::vector<std::uintptr_t> slots = watch::collect_slots(p, client, secs);
    std::printf("watch: %zu slot(s). polling every 2s for up to %ds\n", slots.size(), seconds);
    std::printf("watch: entity list candidate client+0x%llX\n",
                static_cast<unsigned long long>(listOff));
    std::printf("watch: waiting for a local player...\n");

    const int tickMs = 2000;
    int ticks = (seconds * 1000) / tickMs;

    std::setvbuf(stdout, nullptr, _IONBF, 0);

    for (int t = 0; t < ticks; ++t) {
        const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
        if (!watch::canonical(list)) {
            std::printf("  [%3ds] entity list null\n", t * tickMs / 1000);
            Sleep(tickMs);
            continue;
        }

        std::vector<watch::Pawn> pawns;
        for (int idx = 0; idx < 4096; ++idx) {
            const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * (idx >> 9));
            if (!watch::canonical(chunk)) continue;
            const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
            if (!watch::canonical(ent)) continue;
            const std::uint64_t vt = p.read<std::uint64_t>(ent);
            if (vt < client || vt >= client + imageSize) continue;

            const int hp = p.read<int>(ent + off.m_iHealth, -1);
            if (hp < 1 || hp > 100) continue;
            // m_iTeamNum is one byte; reading it as int32 drags the neighbouring
            // bytes in and rejects every real pawn.
            const int team = static_cast<int>(p.read<std::uint8_t>(ent + off.m_iTeamNum, 0xFF));
            if (team != 2 && team != 3) continue;

            const std::uint64_t sn = p.read<std::uint64_t>(ent + off.m_pGameSceneNode);
            if (!watch::canonical(sn)) continue;
            const Vec3 org = p.read<Vec3>(sn + off.snAbsOrigin);
            if (std::fabs(org.x) > 20000.f || std::fabs(org.y) > 20000.f) continue;
            if (std::fabs(org.z) > 5000.f) continue;

            pawns.push_back({ idx, ent, hp, team, org });
        }

        // invert referenced slots to find which entity the engine holds directly
        std::unordered_map<std::uint64_t, std::uintptr_t> byValue;
        for (std::uintptr_t s : slots) {
            const std::uint64_t v = p.read<std::uint64_t>(s);
            if (!watch::canonical(v)) continue;
            if (v >= client && v < client + imageSize) continue;
            byValue.emplace(v, s);
        }

        int localIdx = -1;
        std::uintptr_t localSlot = 0;
        for (const watch::Pawn& pw : pawns) {
            const auto it = byValue.find(pw.ent);
            if (it != byValue.end()) { localIdx = pw.idx; localSlot = it->second; break; }
        }

        if (pawns.empty()) {
            // Distinguish "not spawned" from "netvars wrong": a spawned player
            // still has a designer name even if health/team do not read.
            int playerNamed = 0;
            char firstName[64]{};
            for (int idx = 0; idx < 512; ++idx) {
                const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * (idx >> 9));
                if (!watch::canonical(chunk)) continue;
                const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
                if (!watch::canonical(ent)) continue;
                char nm[64]{};
                if (!watch::name_of(p, ent, nm, sizeof nm)) continue;
                const bool isPlayer = std::strstr(nm, "player") || std::strstr(nm, "Player") ||
                                      std::strstr(nm, "controller") || std::strstr(nm, "_pawn");
                if (!isPlayer) continue;
                ++playerNamed;
                if (!firstName[0]) std::snprintf(firstName, sizeof firstName, "idx %d \"%s\"", idx, nm);
            }

            if (playerNamed)
                std::printf("  [%3ds] 0 player(s) via netvars, but %d player-class entity(ies) "
                            "present (%s) - netvars are wrong, not the spawn\n",
                            t * tickMs / 1000, playerNamed, firstName);
            else
                std::printf("  [%3ds] 0 player entities - no spawn yet\n", t * tickMs / 1000);
            std::fflush(stdout);
            Sleep(tickMs);
            continue;
        }

        std::printf("  [%3ds] %zu player(s)%s\n", t * tickMs / 1000, pawns.size(),
                    localIdx >= 0 ? "  local found" : "  local NOT referenced by any slot");
        for (const watch::Pawn& pw : pawns)
            std::printf("         idx %4d  0x%012llX  hp %3d  team %d  (%.0f %.0f %.0f)%s\n",
                        pw.idx, static_cast<unsigned long long>(pw.ent), pw.hp, pw.team,
                        pw.org.x, pw.org.y, pw.org.z, pw.idx == localIdx ? "  <- local" : "");

        if (localIdx < 0) {
            Sleep(tickMs);
            continue;
        }

        // view matrix: referenced float[16] with a unit w-row that projects the
        // local eye to screen centre
        const watch::Pawn* me = nullptr;
        for (const watch::Pawn& pw : pawns) if (pw.idx == localIdx) me = &pw;
        const int sw = GetSystemMetrics(SM_CXSCREEN);
        const int sh = GetSystemMetrics(SM_CYSCREEN);
        std::printf("         screen %dx%d\n", sw, sh);

        std::uintptr_t vmField = 0;
        float bestErr = 1e9f;
        for (std::uintptr_t s : slots) {
            Mat4 m{};
            if (!p.read_raw(s, &m, sizeof m)) continue;
            const float l3 = std::sqrt(m.m[3][0] * m.m[3][0] + m.m[3][1] * m.m[3][1] +
                                       m.m[3][2] * m.m[3][2]);
            if (!(l3 > 0.98f && l3 < 1.02f)) continue;
            const float l0 = std::sqrt(m.m[0][0] * m.m[0][0] + m.m[0][1] * m.m[0][1] +
                                       m.m[0][2] * m.m[0][2]);
            const float l1 = std::sqrt(m.m[1][0] * m.m[1][0] + m.m[1][1] * m.m[1][1] +
                                       m.m[1][2] * m.m[1][2]);
            if (!(l0 > 0.9f && l0 < 1.1f && l1 > 0.9f && l1 < 1.1f)) continue;

            const Vec3 eye = me->org + p.read<Vec3>(me->ent + off.m_vecViewOffset, { 0.f, 0.f, 64.f });
            Vec2 o{};
            if (!world_to_screen(m, eye, o, static_cast<float>(sw), static_cast<float>(sh))) continue;
            const float err = std::fabs(o.x - sw * 0.5f) + std::fabs(o.y - sh * 0.5f);
            if (err < bestErr) { bestErr = err; vmField = s; }
        }

        std::printf("         local pawn  idx %d  slot client+0x%llX\n", localIdx,
                    static_cast<unsigned long long>(localSlot - client));
        if (vmField)
            std::printf("         view matrix client+0x%llX  (centre error %.1f px)\n",
                        static_cast<unsigned long long>(vmField - client), bestErr);
        else
            std::printf("         view matrix unresolved\n");

        std::printf("\n--- offsets.cfg ---\n");
        std::printf("dwEntityList %llX\n", static_cast<unsigned long long>(listOff));
        std::printf("dwLocalPlayerPawn %llX\n", static_cast<unsigned long long>(localSlot - client));
        if (vmField) std::printf("dwViewMatrix %llX\n", static_cast<unsigned long long>(vmField - client));
        if (vmField && bestErr < 12.f) {
            std::printf("\nlocked. rerun with --selftest to confirm the live chain.\n");
            return 0;
        }
        std::fflush(stdout);
        Sleep(tickMs);
    }

    std::printf("watch: gave up after %ds - no lock\n", seconds);
    return 2;
}
