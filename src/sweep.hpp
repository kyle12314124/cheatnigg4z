#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "watch.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <windows.h>

// Full-range entity sweep. Walks every index the list can address, and reports
// counts plus any slot that looks like a player by name or by health. Answers
// one question with numbers: are there players in this world at all, and do the
// configured netvars read them.
inline int run_sweep(const Offsets& off, std::uintptr_t listOff) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("sweep: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("sweep: no client.dll\n"); return 1; }

    const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
    if (!watch::canonical(list)) { std::printf("sweep: list null\n"); return 1; }

    std::printf("sweep: list 0x%llX  client+0x%llX\n",
                static_cast<unsigned long long>(list),
                static_cast<unsigned long long>(listOff));
    std::printf("       netvars: hp@0x%llX team@0x%llX life@0x%llX sn@0x%llX\n",
                static_cast<unsigned long long>(off.m_iHealth),
                static_cast<unsigned long long>(off.m_iTeamNum),
                static_cast<unsigned long long>(off.m_lifeState),
                static_cast<unsigned long long>(off.m_pGameSceneNode));

    int total = 0, inMod = 0, named = 0, hpSane = 0, namedPlayer = 0, chunks = 0;
    std::printf("  idx  entity         vtable+off   hp   team life  name\n");

    for (int idx = 0; idx < 16384; ++idx) {
        const int chunkIdx = idx >> 9;
        const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * chunkIdx);
        if (!watch::canonical(chunk)) continue;
        if ((idx & 0x1FF) == 0) ++chunks;

        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
        if (!watch::canonical(ent)) continue;
        ++total;

        const std::uint64_t vt = p.read<std::uint64_t>(ent);
        const bool mod = vt >= client && vt < client + imageSize;
        if (mod) ++inMod;

        const int hp = p.read<int>(ent + off.m_iHealth, -1);
        const int team = static_cast<int>(p.read<std::uint8_t>(ent + off.m_iTeamNum, 0xFF));
        const int life = static_cast<int>(p.read<std::uint8_t>(ent + off.m_lifeState, 0xFF));
        const bool sane = hp >= 1 && hp <= 100 && (team == 2 || team == 3);
        if (sane) ++hpSane;

        char nm[64]{};
        const bool hasName = watch::name_of(p, ent, nm, sizeof nm);
        if (hasName) ++named;

        const bool playerish = hasName && (std::strstr(nm, "player") || std::strstr(nm, "Player") ||
                                           std::strstr(nm, "controller") || std::strstr(nm, "_pawn"));
        if (playerish) ++namedPlayer;

        if (sane || playerish)
            std::printf("  %5d  0x%012llX  0x%08llX  %3d  %3d  %4d  %s\n", idx,
                        static_cast<unsigned long long>(ent),
                        static_cast<unsigned long long>(mod ? vt - client : 0),
                        hp, team, life, hasName ? nm : "");
    }

    std::printf("\n  slots with a pointer   %d\n", total);
    std::printf("  vtable in client.dll   %d\n", inMod);
    std::printf("  with a designer name   %d\n", named);
    std::printf("  hp/team netvars sane   %d\n", hpSane);
    std::printf("  player-class by name   %d\n", namedPlayer);
    std::printf("  chunks reachable       %d\n", chunks);
    return 0;
}
