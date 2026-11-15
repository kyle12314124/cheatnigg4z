#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include <windows.h>
#include <cstdio>
#include <cstdint>
#include <cstdlib>

// Field scanner for one object: prints the int32 and float view of a window, so
// a moved netvar shows up as a column instead of a guess.
//   plate.exe --fields <hexaddr> [lo] [hi]        (lo/hi hex, default 0x300..0x400)
inline int run_fields(const char* target, std::uint64_t lo = 0x300, std::uint64_t hi = 0x400) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("fields: cs2.exe not running\n"); return 1; }
    const std::uintptr_t obj = static_cast<std::uintptr_t>(std::strtoull(target, nullptr, 16));
    if (!obj) { std::printf("fields: no address\n"); return 1; }

    std::printf("fields 0x%llX  window 0x%llX..0x%llX\n",
                static_cast<unsigned long long>(obj),
                static_cast<unsigned long long>(lo), static_cast<unsigned long long>(hi));
    std::printf("  off        i32        float      bytes\n");

    for (std::uint64_t o = lo; o + 4 <= hi; o += 4) {
        const std::int32_t i = p.read<std::int32_t>(obj + o, 0);
        const float f = p.read<float>(obj + o, 0.f);
        unsigned char b[4] = {};
        p.read_raw(obj + o, b, 4);
        std::printf("  +0x%04llX  %10d  %9.3f   %02X %02X %02X %02X\n",
                    static_cast<unsigned long long>(o), i, static_cast<double>(f), b[0], b[1], b[2], b[3]);
    }
    return 0;
}
