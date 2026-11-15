#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "game.hpp"
#include <windows.h>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <algorithm>
#include <utility>
#include <vector>

// Skeleton layout probe for one pawn. Prints every pointer field in the scene
// node's model-state window and what the first few "bones" would look like
// through it, so the array offset and the CTransform position offset can be
// read off the live object instead of guessed.
//   plate.exe --bones <pawnhex>
inline int run_bones(const Offsets& off, const char* target) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("bones: cs2.exe not running\n"); return 1; }
    const std::uintptr_t pawn = static_cast<std::uintptr_t>(std::strtoull(target, nullptr, 16));
    if (!pawn) { std::printf("bones: no pawn address\n"); return 1; }

    const std::uintptr_t sn = p.read<std::uintptr_t>(pawn + off.m_pGameSceneNode);
    std::printf("pawn 0x%llX  scene node 0x%llX\n",
                static_cast<unsigned long long>(pawn), static_cast<unsigned long long>(sn));
    if (!sn) return 1;

    const Vec3 org = p.read<Vec3>(sn + off.snAbsOrigin);
    std::printf("origin %.0f %.0f %.0f   dormant byte 0x%02X\n\n",
                org.x, org.y, org.z, p.read<std::uint8_t>(sn + off.snDormant, 0xFF));

    std::printf("  field  pointer        pos@0x0C                pos@0x10\n");
    for (std::uint64_t o = 0x100; o <= 0x400; o += 8) {
        const std::uintptr_t v = p.read<std::uintptr_t>(sn + o);
        if (v < 0x10000) continue;

        const Vec3 a0 = p.read<Vec3>(v + 0x00);
        const Vec3 a1 = p.read<Vec3>(v + 0x20);
        const Vec3 b0 = p.read<Vec3>(v + 0x0C);
        const Vec3 b1 = p.read<Vec3>(v + 0x2C);
        const Vec3 c0 = p.read<Vec3>(v + 0x10);
        const Vec3 c1 = p.read<Vec3>(v + 0x30);

        auto fmt = [](char* buf, std::size_t n, const Vec3& a, const Vec3& b) {
            std::snprintf(buf, n, "(%7.1f %7.1f %7.1f) (%7.1f %7.1f %7.1f)",
                          static_cast<double>(a.x), static_cast<double>(a.y), static_cast<double>(a.z),
                          static_cast<double>(b.x), static_cast<double>(b.y), static_cast<double>(b.z));
        };
        char f0[128], f1[128];
        fmt(f0, sizeof f0, a0, a1);
        fmt(f1, sizeof f1, c0, c1);

        std::printf("  +0x%03llX 0x%012llX  %s  %s\n",
                    static_cast<unsigned long long>(o),
                    static_cast<unsigned long long>(v), f0, f1);
        (void)b0; (void)b1;
    }

    // What the currently configured stride/pos would read through each pointer.
    std::printf("\n  stride 0x%llX pos 0x%llX (from cfg)\n",
                static_cast<unsigned long long>(off.boneStride),
                static_cast<unsigned long long>(off.bonePos));

    // Score every pointer field exactly the way Game::resolve_bones does, so a
    // zero score can be traced to the field or to the scoring.
    const auto plausible = [](const Vec3& v) {
        return v.x == v.x && v.y == v.y && v.z == v.z &&
               std::fabs(v.x) < 20000.f && std::fabs(v.y) < 20000.f &&
               std::fabs(v.z) < 5000.f && !(v.x == 0.f && v.y == 0.f && v.z == 0.f);
    };
    std::printf("\n  field   pos0xC  pos0x10\n");
    for (std::uint64_t o = 0x100; o <= 0x400; o += 8) {
        const std::uintptr_t v = p.read<std::uintptr_t>(sn + o);
        if (v < 0x10000) continue;

        int sc[2] = { 0, 0 };
        const std::uint64_t poss[3] = { 0x00, 0x0C, 0x10 };
        for (int k = 0; k < 2; ++k) {
            int hits = 0;
            for (int b = 0; b <= kRFoot; ++b) {
                const Vec3 v3 = p.read<Vec3>(v + 0x20 * b + poss[k]);
                if (plausible(v3) && (v3 - org).length() < 150.f) ++hits;
            }
            int score = hits;
            const Vec3 pelvis = p.read<Vec3>(v + poss[k]);
            if (plausible(pelvis) && (pelvis - org).length() < 48.f) score += 6;
            const Vec3 head = p.read<Vec3>(v + 0x20 * kHead + poss[k]);
            if (plausible(head)) {
                const float dz = head.z - org.z;
                if (dz > 40.f && dz < 120.f) score += 6;
                if ((head - org).length() < 120.f) score += 3;
            }
            sc[k] = score;
        }
        if (sc[0] || sc[1])
            std::printf("  +0x%03llX  %5d   %5d\n",
                        static_cast<unsigned long long>(o), sc[0], sc[1]);
    }
    return 0;
}

// Bone index map for one pawn: every slot's height above the origin, so the head
// and the feet can be identified by position instead of trusting an index table
// that differs between CS:GO and CS2.
//   plate.exe --bonemap <pawnhex>
inline int run_bonemap(const Offsets& off, const char* target) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("bonemap: cs2.exe not running\n"); return 1; }
    const std::uintptr_t pawn = static_cast<std::uintptr_t>(std::strtoull(target, nullptr, 16));
    if (!pawn) { std::printf("bonemap: no pawn\n"); return 1; }

    Game g(p, off);
    const Vec3 org = g.origin_of(pawn);
    const BoneProbe bp = g.resolve_bones(pawn);
    std::printf("pawn 0x%llX origin %.0f %.0f %.0f  array 0x%llX stride 0x%llX pos 0x%llX score %d\n\n",
                static_cast<unsigned long long>(pawn), org.x, org.y, org.z,
                static_cast<unsigned long long>(bp.array), static_cast<unsigned long long>(bp.stride),
                static_cast<unsigned long long>(bp.pos), bp.score);
    if (!bp) return 1;

    std::vector<std::pair<float, int>> rows;
    for (int b = 0; b < kBoneCount; ++b) {
        const Vec3 v = p.read<Vec3>(bp.array + bp.stride * b + bp.pos);
        rows.push_back({ v.z - org.z, b });
    }
    std::sort(rows.begin(), rows.end(), [](const auto& a, const auto& b) { return a.first > b.first; });

    std::printf("  rank  bone      dz      dx      dy\n");
    for (std::size_t i = 0; i < rows.size(); ++i) {
        const int b = rows[i].second;
        const Vec3 v = p.read<Vec3>(bp.array + bp.stride * b + bp.pos);
        std::printf("  %4zu  %4d  %6.1f  %6.1f  %6.1f\n", i, b,
                    static_cast<double>(v.z - org.z),
                    static_cast<double>(v.x - org.x), static_cast<double>(v.y - org.y));
    }
    return 0;
}
