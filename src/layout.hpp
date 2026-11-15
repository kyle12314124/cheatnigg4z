#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include <windows.h>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>

// Entity-system layout probe. Given a list anchor, try every plausible chunk
// base and entry stride and report which one reads like real entities: vtable
// inside client.dll, health in range, team 2/3. No guessed stride survives it.
inline int run_layout(const Offsets& off, std::uintptr_t listOff) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("layout: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t size = p.module_size(L"client.dll");
    if (!client || !size) { std::printf("layout: no client.dll\n"); return 1; }

    const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
    if (!list) { std::printf("layout: list null at client+0x%llX\n",
                            static_cast<unsigned long long>(listOff)); return 1; }

    std::printf("layout: list 0x%llX  client+0x%llX\n\n",
                static_cast<unsigned long long>(list),
                static_cast<unsigned long long>(listOff));

    constexpr std::size_t kChunk = 0x10000;
    std::vector<std::uint8_t> buf(kChunk);
    const std::uint64_t chunk_bases[] = { 0x10, 0x8, 0x18, 0x20 };
    const std::uint64_t strides[] = { 0x78, 0x70, 0x80, 0x88, 0x68, 0x90, 0x60 };

    std::printf("  chunkbase stride  slots  vt-in-client  hp-sane  max-idx\n");
    for (const std::uint64_t cb : chunk_bases) {
        std::uint64_t ptrs[4] = {};
        if (!p.read_raw(static_cast<std::uintptr_t>(list + cb), ptrs, sizeof ptrs)) continue;

        for (int k = 0; k < 4; ++k) {
            if (!ptrs[k]) continue;
            if (!p.read_raw(static_cast<std::uintptr_t>(ptrs[k]), buf.data(), kChunk)) continue;

            for (const std::uint64_t st : strides) {
                int slots = 0, inClient = 0, sane = 0, maxIdx = -1;
                for (std::size_t o = 0; o + 8 <= kChunk; o += static_cast<std::size_t>(st)) {
                    std::uint64_t e = 0;
                    std::memcpy(&e, buf.data() + o, 8);
                    if (e < 0x10000ull || e > 0x00007FFFFFFFFFFFull) continue;
                    ++slots;
                    const std::uint64_t vt = p.read<std::uint64_t>(e);
                    if (vt < client || vt >= client + size) continue;
                    ++inClient;

                    const int hp = p.read<int>(e + off.m_iHealth, -1);
                    const int tm = static_cast<int>(p.read<std::uint8_t>(e + off.m_iTeamNum, 0xFF));
                    if (hp >= 1 && hp <= 100 && (tm == 2 || tm == 3)) {
                        ++sane;
                        maxIdx = static_cast<int>(o / st);
                    }
                }
                if (slots)
                    std::printf("  0x%02llX      0x%02llX    %5d  %8d      %5d  %5d\n",
                                static_cast<unsigned long long>(cb),
                                static_cast<unsigned long long>(st), slots, inClient, sane, maxIdx);
            }
            std::printf("\n");
        }
    }
    return 0;
}
