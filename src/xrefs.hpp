#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "resolve.hpp"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <unordered_set>
#include <string>
#include <vector>
#include <windows.h>

// Anchor discovery from the binary's own code, not from guesses.
//
// Phase 1 (static): sweep client.dll's .text for `mov reg64, [rip+disp32]`
// (48/4C 8B, modrm mod=00 rm=101) and collect every static address the code
// actually references. A global the engine uses is referenced by instructions;
// a random qword in .data is not. That cuts tens of thousands of .data slots
// down to a few thousand real ones.
//
// Phase 2 (live): classify each referenced target by structure.
//   - entity system: target -> object -> +0x10 chunk array -> instances whose
//     identity pointer yields printable ASCII (the designer name)
//   - local controller: target -> object whose identity name is a player class
//   - view matrix: inline float[16] with a unit w-row
namespace xrefs {

struct Ref {
    std::uintptr_t field = 0;   // address of the static slot / inline data
    int hits = 0;               // how many instructions reference it
};

inline bool canonical(std::uint64_t p) {
    return p > 0x10000ull && p < 0x00007FFFFFFFFFFFull && (p & 7ull) == 0ull;
}

inline bool read_name(Process& p, std::uint64_t obj, std::uint64_t* whereUsed, char* out, int n) {
    out[0] = 0;
    const std::uint64_t ident = p.read<std::uint64_t>(obj + 0x10);
    if (!canonical(ident)) return false;
    for (std::size_t o = 0; o < 0x90; o += 8) {
        const std::uint64_t s = p.read<std::uint64_t>(ident + o);
        if (!canonical(s)) continue;
        char tmp[64]{};
        if (!p.read_raw(static_cast<std::uintptr_t>(s), tmp, 48)) continue;
        int good = 0;
        bool okstr = true;
        for (int i = 0; i < 48; ++i) {
            const unsigned char c = static_cast<unsigned char>(tmp[i]);
            if (c == 0) break;
            if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                c == '_' || c == '.' || c == '-') { ++good; continue; }
            okstr = false;
            break;
        }
        if (!okstr || good < 4) continue;
        std::snprintf(out, static_cast<std::size_t>(n), "%s", tmp);
        if (whereUsed) *whereUsed = ident + o;
        return true;
    }
    return false;
}

} // namespace xrefs

inline int run_xrefs(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("xrefs: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("xrefs: no client.dll\n"); return 1; }

    const std::vector<resolve::Section> secs = resolve::sections(p, client);
    if (secs.empty()) { std::printf("xrefs: no sections\n"); return 1; }

    std::printf("xrefs: client.dll 0x%llX  image 0x%zX\n",
                static_cast<unsigned long long>(client), imageSize);

    // ---- phase 1: collect rip-relative `mov reg, [rip+disp32]` targets in .text ----
    std::size_t textVa = 0, textSize = 0;
    for (const resolve::Section& s : secs) {
        if (s.va > 0x2000) continue;
        textVa = s.va;
        textSize = s.size;
        break;
    }
    if (!textSize) { std::printf("xrefs: no .text\n"); return 1; }

    std::vector<std::uint8_t> code(textSize);
    if (!p.read_raw(client + textVa, code.data(), textSize)) {
        std::printf("xrefs: cannot read .text\n");
        return 1;
    }
    std::printf("        .text 0x%zX..0x%zX  (%zu MB)\n", textVa, textVa + textSize,
                textSize / (1024 * 1024));

    std::unordered_set<std::uintptr_t> seen;
    std::vector<xrefs::Ref> refs;

    for (std::size_t i = 0; i + 7 <= textSize; ++i) {
        const std::uint8_t b0 = code[i];
        if (b0 != 0x48 && b0 != 0x4C) continue;
        if (code[i + 1] != 0x8B) continue;
        if ((code[i + 2] & 0xC7) != 0x05) continue;

        std::int32_t disp = 0;
        std::memcpy(&disp, &code[i + 3], 4);
        const std::int64_t target =
            static_cast<std::int64_t>(textVa + i + 7) + static_cast<std::int64_t>(disp);
        if (target < 0 || static_cast<std::uint64_t>(target) >= imageSize) continue;

        // only slots in writable data can hold a runtime pointer
        bool inData = false;
        for (const resolve::Section& s : secs) {
            if (s.va < 0x100000) continue;
            if (static_cast<std::uint64_t>(target) >= s.va &&
                static_cast<std::uint64_t>(target) + 8 <= static_cast<std::uint64_t>(s.va) + s.size) {
                inData = true;
                break;
            }
        }
        if (!inData) continue;

        const auto slot = static_cast<std::uintptr_t>(client + target);
        if (seen.insert(slot).second) refs.push_back({ slot, 1 });
        else for (xrefs::Ref& r : refs) if (r.field == slot) { ++r.hits; break; }
    }
    std::printf("        %zu referenced data slot(s)\n", refs.size());

    // ---- phase 2: classify live ----
    struct ListHit { std::uintptr_t field; std::uint64_t obj; int named; int ents; char sample[96]; };
    struct CtlHit  { std::uintptr_t field; std::uint64_t obj; char name[64]; std::uint32_t handle; };

    auto make_list_hit = [](std::uintptr_t field, std::uint64_t obj, int named, int ents,
                            const char* sample) {
        ListHit h{};
        h.field = field;
        h.obj = obj;
        h.named = named;
        h.ents = ents;
        std::snprintf(h.sample, sizeof h.sample, "%s", sample);
        return h;
    };
    auto make_ctl_hit = [](std::uintptr_t field, std::uint64_t obj, const char* name,
                           std::uint32_t handle) {
        CtlHit h{};
        h.field = field;
        h.obj = obj;
        h.handle = handle;
        std::snprintf(h.name, sizeof h.name, "%s", name);
        return h;
    };
    struct VmHit   { std::uintptr_t field; };

    std::vector<ListHit> listHits;
    std::vector<CtlHit>  ctlHits;
    std::vector<VmHit>   vmHits;

    for (std::size_t i = 0; i < refs.size(); ++i) {
        if ((i & 0x3FF) == 0) std::printf("\r        classifying %zu/%zu   ", i, refs.size());
        const std::uintptr_t field = refs[i].field;

        // view matrix: inline 16 floats, unit w-row, non-zero scale
        {
            Mat4 m{};
            if (p.read_raw(field, &m, sizeof m)) {
                const float l3 = std::sqrt(m.m[3][0] * m.m[3][0] + m.m[3][1] * m.m[3][1] + m.m[3][2] * m.m[3][2]);
                if (l3 > 0.985f && l3 < 1.015f && m.m[3][3] > 0.001f && m.m[3][3] < 8.f) {
                    const float l5 = std::sqrt(m.m[0][0] * m.m[0][0] + m.m[0][1] * m.m[0][1] + m.m[0][2] * m.m[0][2]);
                    const float l6 = std::sqrt(m.m[1][0] * m.m[1][0] + m.m[1][1] * m.m[1][1] + m.m[1][2] * m.m[1][2]);
                    if (l5 > 0.5f && l5 < 2.f && l6 > 0.5f && l6 < 2.f)
                        vmHits.push_back({ field });
                }
            }
        }

        const std::uint64_t v = p.read<std::uint64_t>(field);
        if (!xrefs::canonical(v)) continue;
        if (v >= client && v < client + imageSize) continue;

        // entity system: v+0x10 -> chunk array, chunk[1..] -> instances
        {
            const std::uint64_t chunk = p.read<std::uint64_t>(v + 0x10);
            if (xrefs::canonical(chunk)) {
                int ents = 0, named = 0;
                char sample[96]{};
                for (int idx = 0; idx < 128; ++idx) {
                    const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * idx);
                    if (!xrefs::canonical(ent)) continue;
                    ++ents;
                    const std::uint64_t vt = p.read<std::uint64_t>(ent);
                    if (vt < client || vt >= client + imageSize) continue;
                    char nm[64]{};
                    if (!xrefs::read_name(p, ent, nullptr, nm, sizeof nm)) continue;
                    ++named;
                    if (!sample[0]) std::snprintf(sample, sizeof sample, "%s", nm);
                }
                if (named >= 3)
                    listHits.push_back(make_list_hit(field, v, named, ents, sample));
            }
        }

        // controller / pawn: object carries a designer name and a pawn handle
        {
            char nm[64]{};
            if (xrefs::read_name(p, v, nullptr, nm, sizeof nm)) {
                const std::uint32_t handle = p.read<std::uint32_t>(v + off.m_hPlayerPawn);
                const std::uint32_t idx = handle & 0x7FFF;
                if (idx >= 1 && idx <= 0x3FFF)
                    ctlHits.push_back(make_ctl_hit(field, v, nm, handle));
            }
        }
    }
    std::printf("\r                                        \r");

    std::printf("\n[entity system]  %zu candidate(s)\n", listHits.size());
    for (std::size_t i = 0; i < listHits.size() && i < 8; ++i)
        std::printf("  client+0x%llX -> 0x%llX  named %d of %d  first \"%s\"\n",
                    static_cast<unsigned long long>(listHits[i].field - client),
                    static_cast<unsigned long long>(listHits[i].obj),
                    listHits[i].named, listHits[i].ents, listHits[i].sample);

    std::printf("\n[local controller]  %zu candidate(s)\n", ctlHits.size());
    for (std::size_t i = 0; i < ctlHits.size() && i < 8; ++i)
        std::printf("  client+0x%llX -> 0x%llX  name \"%s\"  handle 0x%X\n",
                    static_cast<unsigned long long>(ctlHits[i].field - client),
                    static_cast<unsigned long long>(ctlHits[i].obj), ctlHits[i].name,
                    ctlHits[i].handle);

    std::printf("\n[view matrix]  %zu candidate(s)\n", vmHits.size());
    for (std::size_t i = 0; i < vmHits.size() && i < 8; ++i)
        std::printf("  client+0x%llX\n", static_cast<unsigned long long>(vmHits[i].field - client));

    std::printf("\n--- offsets.cfg ---\n");
    if (!listHits.empty())
        std::printf("dwEntityList %llX\n", static_cast<unsigned long long>(listHits.front().field - client));
    if (!ctlHits.empty())
        std::printf("dwLocalPlayerController %llX\n", static_cast<unsigned long long>(ctlHits.front().field - client));
    if (!vmHits.empty())
        std::printf("dwViewMatrix %llX\n", static_cast<unsigned long long>(vmHits.front().field - client));
    return 0;
}
