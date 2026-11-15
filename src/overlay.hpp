#pragma once
#include <windows.h>
#include <d3d11.h>
#include <dwmapi.h>
#include <imgui.h>
#include <imgui_impl_win32.h>
#include <imgui_impl_dx11.h>
#include <cstdio>
#include <functional>

extern IMGUI_IMPL_API LRESULT ImGui_ImplWin32_WndProcHandler(HWND, UINT, WPARAM, LPARAM);

class Overlay {
public:
    using Frame = std::function<void(ImDrawList*, float, float)>;

    bool create(int w, int h, const wchar_t* title) {
        // A fixed window class or title is a free signature: any process on the
        // box can FindWindow it, and a scanner that knows the game can look for
        // one string. One random suffix per run costs nothing and removes the
        // part of the footprint that does not need to be there at all.
        const unsigned long long tag = GetTickCount64() ^
            (static_cast<unsigned long long>(GetCurrentProcessId()) << 17);
        wchar_t cls[48];
        std::swprintf(cls, 48, L"w%04x%04x", static_cast<unsigned>(tag & 0xFFFFu),
                      static_cast<unsigned>((tag >> 16) & 0xFFFFu));

        WNDCLASSEXW wc{};
        wc.cbSize = sizeof wc;
        wc.style = CS_HREDRAW | CS_VREDRAW;
        wc.lpfnWndProc = wnd_proc;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.lpszClassName = cls;
        if (!title || !*title) title = cls;   // no fixed title on the window either
        if (!RegisterClassExW(&wc)) return false;

        hwnd_ = CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            wc.lpszClassName, title, WS_POPUP, 0, 0, w, h,
            nullptr, nullptr, wc.hInstance, nullptr);
        if (!hwnd_) return false;

        // Black is the transparent key; never draw pure black.
        SetLayeredWindowAttributes(hwnd_, RGB(0, 0, 0), 0, LWA_COLORKEY);
        ShowWindow(hwnd_, SW_SHOW);
        UpdateWindow(hwnd_);

        DXGI_SWAP_CHAIN_DESC sd{};
        sd.BufferCount = 2;
        sd.BufferDesc.Width = static_cast<UINT>(w);
        sd.BufferDesc.Height = static_cast<UINT>(h);
        sd.BufferDesc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
        sd.BufferDesc.RefreshRate.Numerator = 0;
        sd.BufferDesc.RefreshRate.Denominator = 1;
        sd.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        sd.OutputWindow = hwnd_;
        sd.SampleDesc.Count = 1;
        sd.Windowed = TRUE;
        sd.SwapEffect = DXGI_SWAP_EFFECT_DISCARD;

        if (FAILED(D3D11CreateDeviceAndSwapChain(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
                D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION,
                &sd, &swap_, &dev_, nullptr, &ctx_))) {
            return false;
        }

        ID3D11Texture2D* back = nullptr;
        if (FAILED(swap_->GetBuffer(0, __uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&back))) || !back) {
            return false;
        }
        dev_->CreateRenderTargetView(back, nullptr, &rtv_);
        back->Release();

        IMGUI_CHECKVERSION();
        ImGui::CreateContext();
        ImGui::GetIO().IniFilename = nullptr;
        apply_style();
        ImGui_ImplWin32_Init(hwnd_);
        ImGui_ImplDX11_Init(dev_, ctx_);

        width_ = w;
        height_ = h;
        return true;
    }

    void run(const Frame& frame) {
        MSG msg{};
        LARGE_INTEGER freq{}, a{}, b{};
        QueryPerformanceFrequency(&freq);
        for (;;) {
            QueryPerformanceCounter(&a);
            while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
                if (msg.message == WM_QUIT) { shutdown(); return; }
            }
            if ((GetAsyncKeyState(VK_END) & 0x8000) || (GetAsyncKeyState(VK_F2) & 0x8000)) break;

            // CS2 re-clips the pointer whenever it feels like it; keep ours free
            // while the panel is up or the mouse drifts back into the game.
            if (interactive_) ClipCursor(nullptr);

            // Menu toggle. INSERT first because that is what every overlay uses,
            // then F1 because 75% and TKL boards do not have Insert at all.
            const bool menu_key = (GetAsyncKeyState(VK_INSERT) & 0x8000) || (GetAsyncKeyState(VK_F1) & 0x8000);
            if (menu_key) {
                if (!insert_down_) {
                    insert_down_ = true;
                    set_interactive(!interactive_);
                }
            } else {
                insert_down_ = false;
            }

            // Nothing to draw and no menu: stop presenting at full rate. The
            // last presented frame was empty, so the screen is already correct,
            // and a full-screen layered surface costs the compositor real time
            // every time it is blended. Messages were drained above, so input
            // and window events still arrive. One probe frame every 80 ms keeps
            // the idle state honest - a target walking into view must not be
            // invisible until the player presses a key.
            if (idle_ && !interactive_) {
                const std::uint64_t now = GetTickCount64();
                if (now - idle_probe_ < 80) { Sleep(6); continue; }
                idle_probe_ = now;
            }

            // Escape closes the panel while it is up. The overlay owns focus in
            // that state, so the key lands here rather than in the game.
            const bool esc_key = (GetAsyncKeyState(VK_ESCAPE) & 0x8000) != 0;
            if (esc_key && !esc_down_ && interactive_) set_interactive(false);
            esc_down_ = esc_key;

            ImGui_ImplDX11_NewFrame();
            ImGui_ImplWin32_NewFrame();
            if (interactive_) pump_pointer();
            ImGui::NewFrame();

            // Frame counter for the panel; the overlay runs on the composition
            // clock, so this is the real draw rate, not a guess.
            {
                static std::uint64_t last = GetTickCount64();
                static int n = 0;
                ++n;
                const std::uint64_t now = GetTickCount64();
                if (now - last >= 500) {
                    fps_ = static_cast<float>(n) * 1000.f / static_cast<float>(now - last);
                    n = 0;
                    last = now;
                }
            }

            frame(ImGui::GetBackgroundDrawList(), static_cast<float>(width_), static_cast<float>(height_));

            ImGui::Render();

            // Stop the clock before Present/DwmFlush: those wait for the
            // compositor, so including them reported the refresh interval instead
            // of our cost. This number is the overlay's own work per frame.
            QueryPerformanceCounter(&b);
            const double ms = static_cast<double>(b.QuadPart - a.QuadPart) * 1000.0 /
                              static_cast<double>(freq.QuadPart);
            frame_ms_ = frame_ms_ * 0.9f + static_cast<float>(ms) * 0.1f;

            const float clear[4] = { 0.f, 0.f, 0.f, 0.f };
            ctx_->OMSetRenderTargets(1, &rtv_, nullptr);
            ctx_->ClearRenderTargetView(rtv_, clear);
            ImGui_ImplDX11_RenderDrawData(ImGui::GetDrawData());
            swap_->Present(0, 0);
            DwmFlush();
        }
        shutdown();
    }

    bool interactive() const { return interactive_; }
    float fps() const { return fps_; }
    float frame_ms() const { return frame_ms_; }

    // Set by the frame callback: true when this frame had nothing to paint and
    // the menu is closed, so the loop can skip compositing altogether.
    void set_idle(bool on) { idle_ = on; }

    void set_interactive(bool on) {
        interactive_ = on;
        if (!hwnd_) return;

        LONG_PTR ex = GetWindowLongPtrW(hwnd_, GWL_EXSTYLE);
        if (on) {
            // Click-through and no-activate both have to go: with NOACTIVATE the
            // window can never take focus, and while CS2 keeps focus it clips the
            // cursor to its own window with the pointer hidden - so the panel is
            // visible but unreachable with the mouse.
            ex &= ~static_cast<LONG_PTR>(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE);
        } else {
            ex |= static_cast<LONG_PTR>(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE);
        }
        SetWindowLongPtrW(hwnd_, GWL_EXSTYLE, ex);
        SetWindowPos(hwnd_, HWND_TOPMOST, 0, 0, 0, 0,
                     SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED);

        if (on) {
            // Steal focus from the game so it releases its cursor clip. Windows
            // blocks SetForegroundWindow from a background process, so
            // SwitchToThisWindow does the lifting - it is the one path that works
            // without the caller already owning the foreground.
            HWND fg = GetForegroundWindow();
            prev_fg_ = fg;
            if (fg && fg != hwnd_) {
                const DWORD tid = GetWindowThreadProcessId(fg, nullptr);
                const DWORD me = GetCurrentThreadId();
                AttachThreadInput(me, tid, TRUE);
                SetForegroundWindow(hwnd_);
                SetFocus(hwnd_);
                AttachThreadInput(me, tid, FALSE);
            }
            if (GetForegroundWindow() != hwnd_) {
                SwitchToThisWindow(hwnd_, TRUE);
                SetForegroundWindow(hwnd_);
            }
            ClipCursor(nullptr);
            while (ShowCursor(TRUE) < 0) {}
            // CS2 may have driven the system cursor's show count down; draw our
            // own so the panel always has a visible pointer.
            ImGui::GetIO().MouseDrawCursor = true;
        } else {
            ClipCursor(nullptr);
            ShowCursor(FALSE);
            ImGui::GetIO().MouseDrawCursor = false;
            // Hand the keyboard back, or the game keeps missing your input until
            // you click into it yourself.
            if (prev_fg_ && IsWindow(prev_fg_)) {
                SetForegroundWindow(prev_fg_);
            }
            prev_fg_ = nullptr;
        }
    }

    void shutdown() {        if (!dev_) return;
        ImGui_ImplDX11_Shutdown();
        ImGui_ImplWin32_Shutdown();
        ImGui::DestroyContext();

        if (rtv_) { rtv_->Release(); rtv_ = nullptr; }
        if (swap_) { swap_->Release(); swap_ = nullptr; }
        if (ctx_) { ctx_->Release(); ctx_ = nullptr; }
        if (dev_) { dev_->Release(); dev_ = nullptr; }
        if (hwnd_) { DestroyWindow(hwnd_); hwnd_ = nullptr; }
    }

private:
    // One dark theme, applied once. The overlay uses a black colour key for
    // transparency, so every panel colour stays clear of pure black and the
    // window background keeps a little alpha for readability over bright maps.
    static void apply_style() {
        ImGuiStyle& s = ImGui::GetStyle();
        s.WindowRounding    = 8.f;
        s.ChildRounding     = 6.f;
        s.FrameRounding     = 5.f;
        s.PopupRounding     = 6.f;
        s.GrabRounding      = 4.f;
        s.TabRounding       = 5.f;
        s.ScrollbarRounding = 6.f;
        s.WindowBorderSize  = 0.f;
        s.ChildBorderSize   = 1.f;
        s.FrameBorderSize   = 0.f;
        s.WindowPadding     = ImVec2(12.f, 12.f);
        s.FramePadding      = ImVec2(8.f, 4.f);
        s.ItemSpacing       = ImVec2(8.f, 6.f);
        s.ItemInnerSpacing  = ImVec2(6.f, 4.f);
        s.ScrollbarSize     = 10.f;
        s.GrabMinSize       = 9.f;
        s.WindowTitleAlign  = ImVec2(0.5f, 0.5f);

        const ImVec4 accent      = ImVec4(0.16f, 0.88f, 0.48f, 1.f);
        const ImVec4 accent_dim  = ImVec4(0.13f, 0.55f, 0.33f, 1.f);
        const ImVec4 bg          = ImVec4(0.055f, 0.059f, 0.071f, 0.96f);
        const ImVec4 bg_child    = ImVec4(0.078f, 0.082f, 0.098f, 0.92f);
        const ImVec4 frame       = ImVec4(0.125f, 0.133f, 0.157f, 1.f);
        const ImVec4 frame_hot   = ImVec4(0.17f, 0.19f, 0.23f, 1.f);
        const ImVec4 line        = ImVec4(0.16f, 0.17f, 0.20f, 1.f);
        const ImVec4 text        = ImVec4(0.90f, 0.92f, 0.95f, 1.f);
        const ImVec4 text_dim    = ImVec4(0.47f, 0.50f, 0.56f, 1.f);

        ImVec4* c = s.Colors;
        c[ImGuiCol_Text]                  = text;
        c[ImGuiCol_TextDisabled]          = text_dim;
        c[ImGuiCol_WindowBg]              = bg;
        c[ImGuiCol_ChildBg]               = bg_child;
        c[ImGuiCol_PopupBg]               = bg_child;
        c[ImGuiCol_Border]                = line;
        c[ImGuiCol_BorderShadow]          = ImVec4(0, 0, 0, 0);
        c[ImGuiCol_FrameBg]               = frame;
        c[ImGuiCol_FrameBgHovered]        = frame_hot;
        c[ImGuiCol_FrameBgActive]         = ImVec4(0.21f, 0.24f, 0.29f, 1.f);
        c[ImGuiCol_TitleBg]               = ImVec4(0.07f, 0.075f, 0.09f, 1.f);
        c[ImGuiCol_TitleBgActive]         = ImVec4(0.09f, 0.10f, 0.12f, 1.f);
        c[ImGuiCol_TitleBgCollapsed]      = bg;
        c[ImGuiCol_MenuBarBg]             = bg_child;
        c[ImGuiCol_ScrollbarBg]           = ImVec4(0.05f, 0.05f, 0.06f, 1.f);
        c[ImGuiCol_ScrollbarGrab]         = frame_hot;
        c[ImGuiCol_ScrollbarGrabHovered]  = accent_dim;
        c[ImGuiCol_ScrollbarGrabActive]   = accent;
        c[ImGuiCol_CheckMark]             = accent;
        c[ImGuiCol_SliderGrab]            = accent_dim;
        c[ImGuiCol_SliderGrabActive]      = accent;
        c[ImGuiCol_Button]                = frame;
        c[ImGuiCol_ButtonHovered]         = frame_hot;
        c[ImGuiCol_ButtonActive]          = accent_dim;
        c[ImGuiCol_Header]                = frame;
        c[ImGuiCol_HeaderHovered]         = frame_hot;
        c[ImGuiCol_HeaderActive]          = accent_dim;
        c[ImGuiCol_Separator]             = line;
        c[ImGuiCol_SeparatorHovered]      = accent_dim;
        c[ImGuiCol_SeparatorActive]       = accent;
        c[ImGuiCol_Tab]                   = ImVec4(0.09f, 0.10f, 0.12f, 1.f);
        c[ImGuiCol_TabHovered]            = frame_hot;
        c[ImGuiCol_TabActive]             = frame;
        c[ImGuiCol_TabUnfocused]          = ImVec4(0.09f, 0.10f, 0.12f, 1.f);
        c[ImGuiCol_TabUnfocusedActive]    = frame;
        c[ImGuiCol_PlotLines]             = accent;
        c[ImGuiCol_PlotHistogram]         = accent;
        c[ImGuiCol_TextSelectedBg]        = ImVec4(accent.x, accent.y, accent.z, 0.35f);
        c[ImGuiCol_NavHighlight]          = accent;
    }

    // Poll the pointer instead of trusting window messages. If CS2 still owns
    // focus or keeps re-clipping, our window never sees WM_MOUSEMOVE and ImGui
    // would sit on a stale position with dead buttons - which is exactly the
    // "panel is there but I cannot click it" symptom.
    void pump_pointer() {
        POINT p{};
        if (!GetCursorPos(&p)) return;
        if (!ScreenToClient(hwnd_, &p)) return;
        ImGuiIO& io = ImGui::GetIO();
        io.AddMousePosEvent(static_cast<float>(p.x), static_cast<float>(p.y));

        static bool was_down = false;
        const bool down = (GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0;
        if (down != was_down) {
            was_down = down;
            io.AddMouseButtonEvent(0, down);
        }
    }

    static LRESULT CALLBACK wnd_proc(HWND h, UINT m, WPARAM w, LPARAM l) {
        if (ImGui_ImplWin32_WndProcHandler(h, m, w, l)) return 1;
        if (m == WM_DESTROY) {
            PostQuitMessage(0);
            return 0;
        }
        return DefWindowProcW(h, m, w, l);
    }

    HWND hwnd_ = nullptr;
    ID3D11Device* dev_ = nullptr;
    ID3D11DeviceContext* ctx_ = nullptr;
    IDXGISwapChain* swap_ = nullptr;
    ID3D11RenderTargetView* rtv_ = nullptr;
    int width_ = 0;
    int height_ = 0;
    bool interactive_ = false;
    bool insert_down_ = false;
    bool esc_down_ = false;
    HWND prev_fg_ = nullptr;
    float fps_ = 0.f;
    float frame_ms_ = 0.f;
    bool idle_ = false;
    std::uint64_t idle_probe_ = 0;
};
