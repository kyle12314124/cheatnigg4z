#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "resolve.hpp"
#include "watch.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>
#include <windows.h>

// Live netvar re-derivation. Finds every entity whose designer name looks like a
// player class, then prints the raw int windows around the fields we care about.
// Used when a spawned pawn exists but health/team/scene-node do not read - the
// offsets are then wrong and this shows the real values instead of guessing.
inline int run_pawnprobe(const Offsets& off, std::uintptr_t listOff) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("pawnprobe: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("pawnprobe: no client.dll\n"); return 1; }

    const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
    if (!watch::canonical(list)) { std::printf("pawnprobe: list null\n"); return 1; }
    std::printf("pawnprobe: list 0x%llX (client+0x%llX)\n",
                static_cast<unsigned long long>(list),
                static_cast<unsigned long long>(listOff));

    std::vector<std::pair<int, std::uint64_t>> hits;
    for (int idx = 0; idx < 1024; ++idx) {
        const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * (idx >> 9));
        if (!watch::canonical(chunk)) continue;
        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
        if (!watch::canonical(ent)) continue;
        const std::uint64_t vt = p.read<std::uint64_t>(ent);
        if (vt < client || vt >= client + imageSize) continue;
        char nm[64]{};
        if (!watch::name_of(p, ent, nm, sizeof nm)) continue;
        const bool isPlayer = std::strstr(nm, "player") || std::strstr(nm, "Player") ||
                              std::strstr(nm, "controller") || std::strstr(nm, "_pawn");
        if (isPlayer) hits.push_back({ idx, ent });
    }

    std::printf("          %zu player-class entity(ies)\n", hits.size());
    for (const auto& h : hits) {
        char nm[64]{};
        watch::name_of(p, h.second, nm, sizeof nm);
        std::printf("\n  idx %4d  0x%012llX  vtable client+0x%llX  \"%s\"\n", h.first,
                    static_cast<unsigned long long>(h.second),
                    static_cast<unsigned long long>(p.read<std::uint64_t>(h.second) - client), nm);

        for (std::uint64_t base : { 0x300ull, 0x340ull, 0xE00ull, 0xF00ull }) {
            std::printf("    +0x%03llX: ", static_cast<unsigned long long>(base));
            for (int i = 0; i < 32; ++i) {
                const int v = p.read<int>(h.second + base + 4ull * i, -999999);
                std::printf("%d ", v);
            }
            std::printf("\n");
        }

        const std::uint64_t sn = p.read<std::uint64_t>(h.second + off.m_pGameSceneNode);
        std::printf("    scene node @0x%llX: 0x%llX\n",
                    static_cast<unsigned long long>(off.m_pGameSceneNode),
                    static_cast<unsigned long long>(sn));
        if (watch::canonical(sn)) {
            for (std::uint64_t base : { 0xB0ull, 0xC0ull, 0xD0ull, 0x1C0ull }) {
                std::printf("      sn+0x%03llX: ", static_cast<unsigned long long>(base));
                for (int i = 0; i < 8; ++i) {
                    const float f = p.read<float>(sn + base + 4ull * i, 0.f);
                    std::printf("%.2f ", f);
                }
                std::printf("\n");
            }
        }
    }
    return 0;
}
