#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include <windows.h>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <unordered_map>
#include <vector>

// Re-derive the two anchors that break first after a patch - dwViewMatrix and
// dwEntityList - using nothing but the local pawn pointer. No stamp is trusted:
// the view matrix is the 4x4 that puts this pawn's eye at screen centre, and
// the entity list is the structure whose chunk array holds this pawn's address.
namespace rd {

inline bool canon(std::uint64_t v) {
    return v > 0x10000ull && v < 0x00007FFFFFFFFFFFull && (v & 0x3ull) == 0ull;
}

// A chunk entry is a CEntityInstance: first qword is a vtable inside client.dll.
inline bool ent_like(Process& p, std::uint64_t e, std::uintptr_t client, std::size_t size) {
    if (!canon(e)) return false;
    const std::uint64_t vt = p.read<std::uint64_t>(e);
    return vt >= client && vt < client + size;
}

} // namespace rd

inline int run_redump(const Offsets& off, const char* cfg_path) {
    std::printf("plate redump - re-deriving anchors from a live pawn\n");
    std::printf("  cfg %s\n\n", cfg_path);

    Process p;
    if (!p.attach(L"cs2.exe")) {
        std::printf("  cs2.exe not running\n");
        return 1;
    }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t size = p.module_size(L"client.dll");
    if (!client || !size) {
        std::printf("  client.dll not found\n");
        return 1;
    }
    std::printf("  client.dll 0x%llX size 0x%zX\n", static_cast<unsigned long long>(client), size);

    // ---- local pawn: the one anchor that already works ----
    const auto team_of = [&](std::uintptr_t pw) {
        return static_cast<int>(p.read<std::uint8_t>(pw + off.m_iTeamNum, 0xFF));
    };

    std::uintptr_t pawn = p.read<std::uintptr_t>(client + off.dwLocalPlayerPawn);
    if (!pawn || (team_of(pawn) != 2 && team_of(pawn) != 3)) {
        std::printf("\n  dwLocalPlayerPawn slot did not yield a pawn - spawn into a live round first.\n");
        return 2;
    }
    std::printf("  local pawn 0x%llX team %d\n", static_cast<unsigned long long>(pawn), team_of(pawn));

    const std::uintptr_t sn = p.read<std::uintptr_t>(pawn + off.m_pGameSceneNode);
    const Vec3 org = sn ? p.read<Vec3>(sn + off.snAbsOrigin) : Vec3{};
    const Vec3 view = p.read<Vec3>(pawn + off.m_vecViewOffset, { 0.f, 0.f, 64.f });
    const Vec3 eye = org + view;
    if (!(std::fabs(eye.x) < 20000.f && std::fabs(eye.y) < 20000.f && std::fabs(eye.z) < 5000.f)) {
        std::printf("  eye position reads as garbage (m_pGameSceneNode / snAbsOrigin stale)\n");
        return 3;
    }
    std::printf("  eye (%.0f %.0f %.0f)\n\n", eye.x, eye.y, eye.z);

    const int sw = GetSystemMetrics(SM_CXSCREEN);
    const int sh = GetSystemMetrics(SM_CYSCREEN);
    const float cx = sw * 0.5f;
    const float cy = sh * 0.5f;
    std::printf("  screen %dx%d\n\n", sw, sh);

    // ---- 1. view matrix: the 4x4 that projects the eye onto screen centre ----
    std::printf("[view matrix]\n");
    std::uintptr_t vm_field = 0;
    float vm_err = 1e9f;
    {
        // The l0/l1 checks used to live here and they were a trap: the projection
        // scales rows 0/1 by 1/tan(fov/2), which is not 1.0 at 4:3, so the real
        // matrix got filtered out. Only row 3 is unit by construction - it is the
        // camera forward vector - and the eye-at-centre test does the rest.
        // Forward from the pawn's own eye angles: the projection row of the real
        // matrix IS the camera forward vector, so a candidate that does not point
        // where the pawn looks is not the matrix, however well it centres. The
        // degenerate all-zero 4x4 maps every point to screen centre and would
        // otherwise win with a perfect score.
        const Vec3 ang = p.read<Vec3>(pawn + off.m_angEyeAngles);
        const float pr = ang.x * 0.017453292f;
        const float yr = ang.y * 0.017453292f;
        const Vec3 fwd{ std::cos(pr) * std::cos(yr), std::cos(pr) * std::sin(yr), -std::sin(pr) };
        const Vec3 right{ fwd.y, -fwd.x, 0.f };
        const Vec3 up{ 0.f, 0.f, 1.f };

        const auto scan = [&](std::uintptr_t base, std::size_t len) -> bool {
            constexpr std::size_t kBlock = 1u << 20;
            std::vector<std::uint8_t> buf(kBlock + 64);
            std::uintptr_t best = 0;
            float best_err = 1e9f;
            int shown = 0;

            for (std::size_t off = 0; off + 64 < len; off += kBlock) {
                const std::size_t n = (len - off) < kBlock ? (len - off) : kBlock;
                if (!p.read_raw(base + off, buf.data(), n)) continue;

                for (std::size_t i = 0; i + 64 <= n; i += 4) {
                    float m[16];
                    std::memcpy(m, buf.data() + i, sizeof m);
                    if (!(std::fabs(m[12]) < 4.f && std::fabs(m[13]) < 4.f && std::fabs(m[14]) < 4.f)) continue;
                    if (!(std::fabs(m[15]) < 1e5f)) continue;
                    if (m[0] == 0.f || m[5] == 0.f) continue;

                    const float l3 = std::sqrt(m[12] * m[12] + m[13] * m[13] + m[14] * m[14]);
                    if (!(l3 > 0.98f && l3 < 1.02f)) continue;

                    const float align = std::fabs(m[12] * fwd.x + m[13] * fwd.y + m[14] * fwd.z);
                    if (align < 0.90f) continue;

                    Mat4 vm{};
                    std::memcpy(&vm.m[0][0], m, sizeof m);

                    Vec2 e{}, s{}, u{};
                    if (!world_to_screen(vm, eye, e, static_cast<float>(sw), static_cast<float>(sh))) continue;
                    if (!world_to_screen(vm, eye + right * 60.f, s, static_cast<float>(sw), static_cast<float>(sh))) continue;
                    if (!world_to_screen(vm, eye + up * 60.f, u, static_cast<float>(sw), static_cast<float>(sh))) continue;

                    const float err = std::fabs(e.x - cx) + std::fabs(e.y - cy);
                    const float spread = std::fabs(s.x - e.x);
                    if (!(err >= 0.f && err < 400.f)) continue;
                    if (shown < 8) {
                        std::printf("  align %.3f  +0x%zX  centre %.1f px  spread %.0f px  up %s\n",
                                    static_cast<double>(align), off + i, err, spread,
                                    u.y < e.y ? "ok" : "INVERTED");
                        ++shown;
                    }
                    if (!(err <= 25.f)) continue;
                    if (!(spread > 6.f && spread < 800.f)) continue;
                    if (!(u.y < e.y - 2.f)) continue;

                    if (err < best_err) { best_err = err; best = base + off + i; }
                }
            }

            if (!best) return false;
            vm_field = best;
            vm_err = best_err;
            return true;
        };

        if (scan(client, size)) {
            std::printf("  dwViewMatrix %llX    (centre error %.1f px)\n",
                        static_cast<unsigned long long>(vm_field - client), vm_err);
        } else if (scan(p.module(L"scenesystem.dll"), p.module_size(L"scenesystem.dll")) ||
                   scan(p.module(L"engine2.dll"), p.module_size(L"engine2.dll"))) {
            std::printf("  found outside client.dll - the anchor moved module, tell the bench\n");
            vm_field = 0;
        } else {
            std::printf("  no candidate anywhere - the camera is not on this pawn (dead / spectating)\n");
        }
    }

    // ---- 2. entity list: structure whose chunk array holds this pawn ----
    std::printf("\n[entity list]\n");
    std::uintptr_t listSlot = 0;
    std::uint64_t listBase = 0;
    {
        constexpr std::size_t kBlock = 1u << 20;
        constexpr std::size_t kChunk = 0x10000;
        std::vector<std::uint8_t> buf(kBlock + 64);
        std::vector<std::uint8_t> chunk(kChunk);

        std::vector<std::uintptr_t> slots;
        std::vector<std::uint64_t> values;
        std::vector<std::uint8_t> seen;

        // every 16-aligned heap pointer held in client.dll's image is a candidate
        for (std::size_t base = 0; base + 8 < size; base += kBlock) {
            const std::size_t n = (size - base) < kBlock ? (size - base) : kBlock;
            if (!p.read_raw(client + base, buf.data(), n)) continue;
            for (std::size_t i = 0; i + 8 <= n; i += 8) {
                std::uint64_t v = 0;
                std::memcpy(&v, buf.data() + i, 8);
                if (v < 0x100000ull || v > 0x00007FFFFFFFFFFFull) continue;
                if ((v & 0xF) != 0) continue;
                if (v >= client && v < client + size) continue;   // module pointer, not heap
                slots.push_back(client + base + i);
                values.push_back(v);
            }
        }
        std::printf("  %zu candidate slot(s)\n", slots.size());

        const std::uint64_t chunk_bases[] = { 0x10, 0x8, 0x18, 0x20 };
        std::uint32_t found_idx = 0;
        std::uint64_t found_stride = 0;

        for (std::size_t s = 0; s < slots.size() && !listSlot; ++s) {
            const std::uint64_t L = values[s];
            for (const std::uint64_t cb : chunk_bases) {
                std::uint64_t ptrs[2] = { 0, 0 };
                if (!p.read_raw(static_cast<std::uintptr_t>(L + cb), ptrs, sizeof ptrs)) continue;
                if (!rd::canon(ptrs[0])) continue;

                // chunk[0] must look like an entity page before paying for 64 KB
                std::uint64_t head[4] = {};
                if (!p.read_raw(static_cast<std::uintptr_t>(ptrs[0]), head, sizeof head)) continue;
                int entish = 0;
                for (const std::uint64_t e : head) if (rd::ent_like(p, e, client, size)) ++entish;
                if (entish < 1) continue;

                if (!p.read_raw(static_cast<std::uintptr_t>(ptrs[0]), chunk.data(), kChunk)) continue;
                for (std::size_t o = 0; o + 8 <= kChunk; o += 8) {
                    std::uint64_t v = 0;
                    std::memcpy(&v, chunk.data() + o, 8);
                    if (v != pawn) continue;

                    listSlot = slots[s];
                    listBase = L;
                    found_idx = static_cast<std::uint32_t>(o / 120);
                    found_stride = 120;
                    if (o % 120 != 0) {
                        for (const std::uint64_t st : { 0x70ull, 0x80ull, 0x88ull, 0x90ull, 0x68ull }) {
                            if (o % st == 0) { found_stride = st; found_idx = static_cast<std::uint32_t>(o / st); break; }
                        }
                    }
                    std::printf("  pawn found at chunk slot %zu, byte 0x%zX\n", static_cast<std::size_t>(o / 8), o);
                    std::printf("  chunk base 0x%llX  stride 0x%llX  index %u\n",
                                static_cast<unsigned long long>(cb),
                                static_cast<unsigned long long>(found_stride), found_idx);
                    break;
                }
                if (listSlot) break;
            }
            (void)seen;
        }

        if (!listSlot) {
            std::printf("  pawn address not found in any chunked structure - not spawned?\n");
        } else {
            std::printf("  dwEntityList %llX    (slot 0x%llX -> 0x%llX)\n",
                        static_cast<unsigned long long>(listSlot - client),
                        static_cast<unsigned long long>(listSlot),
                        static_cast<unsigned long long>(listBase));
        }
    }

    // ---- paste block ----
    std::printf("\n--- paste into offsets.cfg ---\n");
    if (vm_field) std::printf("dwViewMatrix %llX\n", static_cast<unsigned long long>(vm_field - client));
    if (listSlot) std::printf("dwEntityList %llX\n", static_cast<unsigned long long>(listSlot - client));
    if (vm_field && listSlot && vm_err < 40.f) {
        std::printf("\nboth anchors resolved. rerun: plate.exe --verify\n");
    } else {
        std::printf("\npartial. paste what resolved, rerun, and send the output.\n");
    }
    return 0;
}
