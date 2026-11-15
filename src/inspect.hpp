#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "resolve.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <string>
#include <vector>
#include <windows.h>

// Object inspector: prints an object's inline qwords, resolving anything that
// points into client.dll, and printing strings reachable through its first
// pointers. No offset assumptions - used to identify entity classes from the
// binary's own data (vtable, designer name) instead of from a schema guess.
namespace insp {

inline bool read_str(Process& p, std::uint64_t addr, char* out, int n) {
    if (!out || n < 2) return false;
    out[0] = 0;
    return p.read_raw(static_cast<std::uintptr_t>(addr), out, static_cast<std::size_t>(n));
}

inline bool printable(const char* s, int n) {
    int good = 0;
    for (int i = 0; i < n; ++i) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        if (c == 0) return good >= 3;
        if (c >= 0x20 && c < 0x7F) { ++good; continue; }
        return false;
    }
    return good >= 3;
}

// Any pointer that lands in a mapped module -> "name+rva". Falls back to heap.
struct Mod { std::uint64_t base; std::size_t size; wchar_t name[64]; };

inline std::vector<Mod> modules(Process& p) {
    std::vector<Mod> out;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, p.pid());
    if (snap == INVALID_HANDLE_VALUE) return out;
    MODULEENTRY32W me{};
    me.dwSize = sizeof me;
    for (BOOL ok = Module32FirstW(snap, &me); ok; ok = Module32NextW(snap, &me)) {
        Mod m{};
        m.base = reinterpret_cast<std::uint64_t>(me.modBaseAddr);
        m.size = me.modBaseSize;
        wcsncpy_s(m.name, me.szModule, _TRUNCATE);
        out.push_back(m);
    }
    CloseHandle(snap);
    return out;
}

inline std::string describe(const std::vector<Mod>& mods, std::uint64_t v) {
    char buf[160];
    for (const Mod& m : mods) {
        if (v >= m.base && v < m.base + m.size) {
            char narrow[64]{};
            WideCharToMultiByte(CP_UTF8, 0, m.name, -1, narrow, 63, nullptr, nullptr);
            std::snprintf(buf, sizeof buf, "%s+0x%llX", narrow,
                          static_cast<unsigned long long>(v - m.base));
            return buf;
        }
    }
    return {};
}

} // namespace insp

inline int run_inspect(const Offsets& off, std::uint64_t addr) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("inspect: cs2.exe not running\n"); return 1; }
    (void)off;
    const std::vector<insp::Mod> mods = insp::modules(p);

    std::printf("inspect 0x%llX\n", static_cast<unsigned long long>(addr));
    std::printf("  off        qword                int32      float      note\n");

    alignas(8) unsigned char raw[0x800]{};
    if (!p.read_raw(static_cast<std::uintptr_t>(addr), raw, sizeof raw)) {
        std::printf("  cannot read 0x%llX\n", static_cast<unsigned long long>(addr));
        return 1;
    }

    for (std::size_t o = 0; o < 0x200; o += 8) {
        std::uint64_t v = 0;
        std::memcpy(&v, &raw[o], 8);
        std::int32_t asI = 0;
        std::memcpy(&asI, &raw[o], 4);
        float asF = 0.f;
        std::memcpy(&asF, &raw[o], 4);

        std::string note = insp::describe(mods, v);
        if (note.empty()) {
            char s[40]{};
            if (insp::read_str(p, v, s, 32) && insp::printable(s, 32)) note = std::string("str \"") + s + "\"";
        }
        std::printf("  +0x%03zX  0x%016llX  %11d  %9.3f  %s\n", o,
                    static_cast<unsigned long long>(v), asI,
                    (asF == asF) ? asF : 0.f, note.c_str());
    }
    return 0;
}

// Walks an entity list and prints, per slot, the vtable and any ASCII strings
// reachable from the identity pointer at +0x10 (designer name lives there in
// Source 2).
inline int run_ents(const Offsets& off, std::uintptr_t listOff) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("ents: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("ents: no client.dll\n"); return 1; }
    const std::vector<insp::Mod> mods = insp::modules(p);

    const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
    if (!resolve::canonical(list)) {
        std::printf("ents: null list at client+0x%llX\n", static_cast<unsigned long long>(listOff));
        return 1;
    }
    std::printf("ents: list 0x%llX  (client+0x%llX)\n",
                static_cast<unsigned long long>(list),
                static_cast<unsigned long long>(listOff));
    std::printf("  idx  entity         vtable            identity       designer / strings\n");

    for (int idx = 0; idx < 512; ++idx) {
        const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * (idx >> 9));
        if (!resolve::canonical(chunk)) continue;
        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
        if (!resolve::canonical(ent)) continue;
        const std::uint64_t vt = p.read<std::uint64_t>(ent);
        if (vt < client || vt >= client + imageSize) continue;

        const std::uint64_t ident = p.read<std::uint64_t>(ent + 0x10);

        char line[160]{};
        if (resolve::canonical(ident)) {
            for (std::size_t o = 0; o < 0x80 && line[0] == 0; o += 8) {
                const std::uint64_t s = p.read<std::uint64_t>(ident + o);
                char tmp[48]{};
                if (!insp::read_str(p, s, tmp, 40)) continue;
                if (insp::printable(tmp, 40)) std::snprintf(line, sizeof line, "+0x%zX %s", o, tmp);
            }
        }
        std::printf("  %3d  0x%012llX  0x%08llX     0x%012llX  %s\n",
                    idx, static_cast<unsigned long long>(ent),
                    static_cast<unsigned long long>(vt - client),
                    static_cast<unsigned long long>(ident), line);
        (void)off; (void)mods;
    }
    return 0;
}
