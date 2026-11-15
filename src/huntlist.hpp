#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "resolve.hpp"
#include "watch.hpp"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>
#include <windows.h>

// Finds the entity system by player content, not by class names or by trusting a
// stamp. A world with players in it has many instances whose health reads 2..100
// and whose team reads 2 or 3 - no name resolution involved. Health and team are
// tested at a small set of neighbouring offsets so a 4-byte schema slip cannot
// hide the whole world.
namespace hunt {

struct Score { int hpSane = 0; int teamSane = 0; int both = 0; int vtableOk = 0; };

inline bool canonical(std::uint64_t p) {
    return p > 0x10000ull && p < 0x00007FFFFFFFFFFFull && (p & 7ull) == 0ull;
}

inline Score score_chunk(Process& p, std::uint64_t chunk, std::uintptr_t client,
                         std::size_t imageSize, int cap = 1024) {
    Score s{};
    for (int i = 0; i < cap; ++i) {
        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * i);
        if (!canonical(ent)) continue;
        const std::uint64_t vt = p.read<std::uint64_t>(ent);
        if (vt >= client && vt < client + imageSize) ++s.vtableOk;

        bool hp = false, team = false;
        for (std::uint64_t o : { 0x344ull, 0x348ull }) {
            const int v = p.read<int>(ent + o, -1);
            if (v >= 2 && v <= 100) { hp = true; break; }
        }
        for (std::uint64_t o : { 0x3E4ull, 0x3E6ull }) {
            const int v = p.read<int>(ent + o, -1);
            if (v == 2 || v == 3) { team = true; break; }
        }
        if (hp) ++s.hpSane;
        if (team) ++s.teamSane;
        if (hp && team) ++s.both;
    }
    return s;
}

} // namespace hunt

inline int run_huntlist(const Offsets& off, bool fullData) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("huntlist: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("huntlist: no client.dll\n"); return 1; }

    const std::vector<resolve::Section> secs = resolve::sections(p, client);
    if (secs.empty()) { std::printf("huntlist: no sections\n"); return 1; }

    std::vector<std::uintptr_t> slots;
    if (fullData) {
        std::vector<std::uint8_t> buf(4 * 1024 * 1024);
        for (const resolve::Section& s : secs) {
            if (s.va < 0x100000) continue;
            for (std::uint32_t base = 0; base < s.size; base += static_cast<std::uint32_t>(buf.size()) - 4096) {
                const std::size_t len = std::min<std::size_t>(buf.size(), s.size - base);
                if (!p.read_raw(client + s.va + base, buf.data(), len)) continue;
                for (std::size_t i = 0; i + 8 <= len; i += 8) {
                    const std::uint64_t v = *reinterpret_cast<const std::uint64_t*>(&buf[i]);
                    if (!hunt::canonical(v)) continue;
                    if (v >= client && v < client + imageSize) continue;
                    slots.push_back(client + s.va + base + i);
                }
            }
        }
    } else {
        slots = watch::collect_slots(p, client, secs);
    }

    std::printf("huntlist: %zu candidate slot(s)%s\n", slots.size(),
                fullData ? " (whole writable data)" : " (code-referenced only)");

    struct Hit { std::uintptr_t field; std::uint64_t list; hunt::Score sc; };
    std::vector<Hit> hits;

    for (std::uintptr_t field : slots) {
        const std::uint64_t list = p.read<std::uint64_t>(field);
        if (!hunt::canonical(list)) continue;
        if (list >= client && list < client + imageSize) continue;

        // Players do not have to sit in the first chunk - map entities populate
        // chunk 0. Score every chunk the entity system exposes.
        hunt::Score sc{};
        for (int c = 0; c < 8; ++c) {
            const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 16ull * c);
            if (!hunt::canonical(chunk)) continue;
            const hunt::Score part = hunt::score_chunk(p, chunk, client, imageSize);
            sc.hpSane += part.hpSane;
            sc.teamSane += part.teamSane;
            sc.both += part.both;
            sc.vtableOk += part.vtableOk;
        }
        if (sc.both >= 1) hits.push_back({ field, list, sc });
    }

    std::sort(hits.begin(), hits.end(),
              [](const Hit& a, const Hit& b) { return a.sc.both > b.sc.both; });

    std::printf("\n[player-bearing worlds]  %zu\n", hits.size());
    for (std::size_t i = 0; i < hits.size() && i < 10; ++i) {
        std::printf("  client+0x%llX -> 0x%llX   hp-sane %d  team-sane %d  both %d  vtable %d\n",
                    static_cast<unsigned long long>(hits[i].field - client),
                    static_cast<unsigned long long>(hits[i].list),
                    hits[i].sc.hpSane, hits[i].sc.teamSane, hits[i].sc.both, hits[i].sc.vtableOk);
    }
    if (hits.empty()) {
        std::printf("  none - no chunk in any candidate world holds a player-shaped instance\n");
        return 2;
    }
    std::printf("\n--- offsets.cfg ---\ndwEntityList %llX\n",
                static_cast<unsigned long long>(hits.front().field - client));
    (void)off;
    return 0;
}
