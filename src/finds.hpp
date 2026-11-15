#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "resolve.hpp"
#include "watch.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <string>
#include <vector>
#include <windows.h>

// Finds static slots that hold an entity of a named class.
//
// Every Source 2 entity instance carries an identity pointer at +0x10, and that
// identity carries the designer name string. Matching the string EXACTLY is what
// separates a real instance from the schema tables and class-name arrays that a
// substring match drowns in. The slot that holds the local controller is the one
// the engine writes every frame - a global, not a list entry.
inline int run_finds(const Offsets& off, const char* want) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("finds: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("finds: no client.dll\n"); return 1; }

    const std::vector<resolve::Section> secs = resolve::sections(p, client);
    const std::vector<std::uintptr_t> slots = watch::collect_slots(p, client, secs);
    std::printf("finds: %zu slot(s), looking for designer name \"%s\"\n", slots.size(), want);

    int found = 0;
    for (std::uintptr_t slot : slots) {
        const std::uint64_t v = p.read<std::uint64_t>(slot);
        if (!watch::canonical(v)) continue;
        if (v >= client && v < client + imageSize) continue;

        const std::uint64_t ident = p.read<std::uint64_t>(v + 0x10);
        if (!watch::canonical(ident)) continue;

        alignas(8) unsigned char id[0xA0]{};
        if (!p.read_raw(static_cast<std::uintptr_t>(ident), id, sizeof id)) continue;

        bool hit = false;
        std::size_t at = 0;
        for (std::size_t q = 0; q < 0xA0; q += 8) {
            std::uint64_t s = 0;
            std::memcpy(&s, &id[q], 8);
            if (!watch::canonical(s)) continue;
            char str[64]{};
            if (!p.read_raw(static_cast<std::uintptr_t>(s), str, 48)) continue;
            if (std::strcmp(str, want) != 0) continue;
            hit = true;
            at = q;
            break;
        }
        if (!hit) continue;

        ++found;
        const int hp = p.read<int>(v + off.m_iHealth, -1);
        const int team = p.read<int>(v + off.m_iTeamNum, -1);
        const std::uint32_t h928 = p.read<std::uint32_t>(v + off.m_hPlayerPawn, 0);
        std::printf("  client+0x%-10llX -> 0x%012llX  name@+0x%02zX  hp %d team %d  hPlayerPawn(0x%llX) 0x%X\n",
                    static_cast<unsigned long long>(slot - client),
                    static_cast<unsigned long long>(v), at, hp, team,
                    static_cast<unsigned long long>(off.m_hPlayerPawn), h928);
    }
    std::printf("finds: %d slot(s) hold a \"%s\"\n", found, want);
    return found ? 0 : 2;
}
