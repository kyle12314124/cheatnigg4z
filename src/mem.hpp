#pragma once
#include <windows.h>
#include <tlhelp32.h>
#include <psapi.h>
#include <cstdint>
#include <cstddef>

class Process {
public:
    ~Process() { if (h_) CloseHandle(h_); }

    bool attach(const wchar_t* exe) {
        HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if (snap == INVALID_HANDLE_VALUE) return false;

        PROCESSENTRY32W pe{};
        pe.dwSize = sizeof pe;
        DWORD found = 0;
        for (BOOL ok = Process32FirstW(snap, &pe); ok; ok = Process32NextW(snap, &pe)) {
            if (_wcsicmp(pe.szExeFile, exe) == 0) { found = pe.th32ProcessID; break; }
        }
        CloseHandle(snap);
        if (!found) return false;

        h_ = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, found);
        if (!h_) return false;
        pid_ = found;
        return true;
    }

    std::uintptr_t module(const wchar_t* name) const {
        if (!h_) return 0;
        HMODULE mods[1024];
        DWORD need = 0;
        if (!EnumProcessModulesEx(h_, mods, sizeof mods, &need, LIST_MODULES_ALL)) return 0;

        const DWORD count = need / sizeof(HMODULE);
        for (DWORD i = 0; i < count; ++i) {
            wchar_t buf[MAX_PATH]{};
            if (!GetModuleBaseNameW(h_, mods[i], buf, MAX_PATH)) continue;
            if (_wcsicmp(buf, name) == 0) return reinterpret_cast<std::uintptr_t>(mods[i]);
        }
        return 0;
    }

    template <class T>
    T read(std::uintptr_t addr, T def = T{}) const {
        T v{};
        return read_raw(addr, &v, sizeof v) ? v : def;
    }

    bool read_raw(std::uintptr_t addr, void* dst, std::size_t n) const {
        if (!h_ || addr < 0x10000 || addr > 0x00007FFFFFFEFFFFull) return false;
        SIZE_T got = 0;
        return ReadProcessMemory(h_, reinterpret_cast<LPCVOID>(addr), dst, n, &got) && got == n;
    }

    bool ok() const { return h_ != nullptr; }
    DWORD pid() const { return pid_; }

    std::size_t module_size(const wchar_t* name) const {
        if (!h_) return 0;
        HMODULE mods[1024];
        DWORD need = 0;
        if (!EnumProcessModulesEx(h_, mods, sizeof mods, &need, LIST_MODULES_ALL)) return 0;
        const DWORD count = need / sizeof(HMODULE);
        for (DWORD i = 0; i < count; ++i) {
            wchar_t buf[MAX_PATH]{};
            if (!GetModuleBaseNameW(h_, mods[i], buf, MAX_PATH)) continue;
            if (_wcsicmp(buf, name) != 0) continue;
            MODULEINFO mi{};
            if (!GetModuleInformation(h_, mods[i], &mi, sizeof mi)) return 0;
            return mi.SizeOfImage;
        }
        return 0;
    }

    void detach() {
        if (h_) { CloseHandle(h_); h_ = nullptr; }
        pid_ = 0;
    }

private:
    HANDLE h_ = nullptr;
    DWORD  pid_ = 0;
};
