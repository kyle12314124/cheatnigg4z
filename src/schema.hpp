#pragma once
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>
#include <fstream>

// Static netvar extraction straight out of the installed client.dll.
// Schema field records store the name as a 32-bit tagged RVA (0x80000000 | rva)
// with the class offset 0x10 bytes earlier. No game process required.
namespace schema {

struct Pe {
    std::vector<std::uint8_t> data;
    std::uint32_t rdata_va = 0, rdata_raw = 0, rdata_size = 0;

    bool load(const char* path) {
        std::ifstream f(path, std::ios::binary);
        if (!f) return false;
        f.seekg(0, std::ios::end);
        const std::streamoff n = f.tellg();
        if (n <= 0) return false;
        f.seekg(0);
        data.resize(static_cast<std::size_t>(n));
        f.read(reinterpret_cast<char*>(data.data()), n);
        if (!f) return false;

        const std::uint32_t pe = u32(0x3C);
        if (u32(pe) != 0x00004550) return false;
        const std::uint16_t nsec = u16(pe + 6);
        const std::uint16_t opt = u16(pe + 20);
        const std::uint32_t sec = pe + 24 + opt;

        for (std::uint16_t i = 0; i < nsec; ++i) {
            const std::uint32_t o = sec + i * 40u;
            std::string name(reinterpret_cast<const char*>(&data[o]), 8);
            name = name.c_str();
            const std::uint32_t vs = u32(o + 8);
            const std::uint32_t va = u32(o + 12);
            const std::uint32_t raw = u32(o + 20);
            if (name == ".rdata") { rdata_va = va; rdata_raw = raw; rdata_size = vs; }
        }
        return rdata_size != 0;
    }

    std::uint16_t u16(std::size_t o) const { return static_cast<std::uint16_t>(data[o] | (data[o + 1] << 8)); }
    std::uint32_t u32(std::size_t o) const {
        return static_cast<std::uint32_t>(data[o])
             | (static_cast<std::uint32_t>(data[o + 1]) << 8)
             | (static_cast<std::uint32_t>(data[o + 2]) << 16)
             | (static_cast<std::uint32_t>(data[o + 3]) << 24);
    }

    long file_of_rva(std::uint32_t rva) const { return static_cast<long>(rdata_raw) + (rva - rdata_va); }

    std::string str_at_rva(std::uint32_t rva) const {
        const long f = file_of_rva(rva);
        if (f < 0 || static_cast<std::size_t>(f) >= data.size()) return "?";
        std::string s;
        for (long i = f; i < static_cast<long>(data.size()) && data[i] && s.size() < 96; ++i) s.push_back(static_cast<char>(data[i]));
        return s;
    }

    long find(const std::string& needle) const {
        if (needle.size() > data.size()) return -1;
        for (std::size_t i = 0; i + needle.size() < data.size(); ++i) {
            if (data[i] != static_cast<std::uint8_t>(needle[0])) continue;
            if (std::memcmp(&data[i], needle.data(), needle.size()) == 0) return static_cast<long>(i);
        }
        return -1;
    }
};

struct Hit {
    std::uint32_t offset = 0;
    std::uint32_t at = 0;
};

inline bool field(const Pe& pe, const std::string& name, Hit& out) {
    const long strFile = pe.find(name + std::string(1, '\0'));
    if (strFile < 0) return false;

    const std::uint32_t strRva = static_cast<std::uint32_t>(strFile - pe.rdata_raw) + pe.rdata_va;
    const std::uint32_t tagged = strRva | 0x80000000u;

    const std::uint8_t pat[4] = {
        static_cast<std::uint8_t>(tagged & 0xFF), static_cast<std::uint8_t>((tagged >> 8) & 0xFF),
        static_cast<std::uint8_t>((tagged >> 16) & 0xFF), static_cast<std::uint8_t>((tagged >> 24) & 0xFF)
    };

    for (std::size_t i = 0x20; i + 4 < pe.data.size(); ++i) {
        if (std::memcmp(&pe.data[i], pat, 4) != 0) continue;
        out.at = static_cast<std::uint32_t>(i);
        out.offset = pe.u32(i - 0x10);
        return true;
    }
    return false;
}

} // namespace schema

inline int run_schema(const char* forced_path) {
    static const char* kPaths[] = {
        "C:\\Program Files (x86)\\Steam\\steamapps\\common\\Counter-Strike Global Offensive\\game\\csgo\\bin\\win64\\client.dll",
        "C:\\Program Files\\Steam\\steamapps\\common\\Counter-Strike Global Offensive\\game\\csgo\\bin\\win64\\client.dll",
        "D:\\SteamLibrary\\steamapps\\common\\Counter-Strike Global Offensive\\game\\csgo\\bin\\win64\\client.dll",
        "E:\\SteamLibrary\\steamapps\\common\\Counter-Strike Global Offensive\\game\\csgo\\bin\\win64\\client.dll",
    };

    schema::Pe pe;
    const char* used = nullptr;
    if (forced_path && pe.load(forced_path)) used = forced_path;
    for (int i = 0; !used && i < 4; ++i) if (pe.load(kPaths[i])) used = kPaths[i];

    if (!used) {
        std::printf("schema: client.dll not found. pass a path: plate.exe --schema \"C:\\...\\client.dll\"\n");
        return 1;
    }

    std::printf("schema: %s\n", used);
    std::printf("        .rdata va 0x%X raw 0x%X size 0x%X\n\n", pe.rdata_va, pe.rdata_raw, pe.rdata_size);
    std::printf("  %-22s %-8s %s\n", "field", "offset", "record");

    static const char* kFields[] = {
        "m_pGameSceneNode", "m_iMaxHealth", "m_iHealth", "m_lifeState", "m_iTeamNum",
        "m_angEyeAngles", "m_vecViewOffset", "m_vecAbsOrigin", "m_iShotsFired",
        "m_bDormant", "m_flFlashDuration", "m_hPlayerPawn", "m_sSanitizedPlayerName",
        "m_pClippingWeapon", "m_iIDEntIndex", "m_szLastPlaceName"
    };

    int found = 0;
    for (const char* f : kFields) {
        schema::Hit h;
        if (!schema::field(pe, f, h)) {
            std::printf("  %-22s %-8s absent\n", f, "-");
            continue;
        }
        if (h.offset > 0x40000) {
            std::printf("  %-22s 0x%-6X implausible (0x%X) - ambiguous record\n", f, h.offset, h.at);
            continue;
        }
        std::printf("  %-22s 0x%-6X @0x%X\n", f, h.offset, h.at);
        ++found;
    }

    std::printf("\n  %d field(s) resolved. runtime --probe is the confirmation pass.\n", found);
    return 0;
}
