/* What Windows-MCP loads into the programs on a hidden desktop. in_program.py loads it and says why.
   After a change, build it again with: python scripts/build_in_program_dll.py */
#include <windows.h>

/* The hash of this file, by which a test finds out that the DLL was built from it. */
__declspec(dllexport) const char Source[] = SOURCE_HASH;

/* Leave the name of this process's window station as a property of the window, as a hash (FNV-1a). */
static void Report(HWND window)
{
   WCHAR name[128];
   DWORD size, hash = 2166136261u;
   int i;
   if(!GetUserObjectInformationW(GetProcessWindowStation(), UOI_NAME, name, sizeof(name), &size)) name[0] = 0;
   for(i = 0; name[i]; i++) hash = (hash ^ name[i]) * 16777619u;
   SetPropW(window, L"WindowsMCP.WindowStation", (HANDLE)(ULONG_PTR)hash);
}

/* Where Windows-MCP last pointed in this program, on the screen. */
static POINT pointer;

static BOOL WINAPI CursorPos(POINT* point)
{
   *point = pointer;
   return TRUE;
}

static DWORD WINAPI MessagePos(void)
{
   return (DWORD)MAKELONG(pointer.x, pointer.y);
}

/* Make a function of Windows jump to one of ours: mov rax, <address>; jmp rax. */
static void Replace(const char* name, void* ours)
{
   BYTE jump[12] = { 0x48, 0xB8, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xE0 };
   BYTE* code = (BYTE*)GetProcAddress(GetModuleHandleW(L"user32.dll"), name);
   DWORD before;
   int i;
   *(void**)(jump + 2) = ours;
   /* Functions begin at multiples of 16, so nothing else is overwritten. */
   if(!code || (ULONG_PTR)code % 16) return;
   /* It can jump to the DLL of another installation of Windows-MCP, which nobody tells anything any more. */
   if(code[0] == jump[0] && *(void**)(code + 2) == ours) return;
   if(!VirtualProtect(code, sizeof(jump), PAGE_EXECUTE_READWRITE, &before)) return;
   for(i = 0; i < sizeof(jump); i++) code[i] = jump[i];
   VirtualProtect(code, sizeof(jump), before, &before);
   FlushInstructionCache(GetCurrentProcess(), code, sizeof(jump));
}

/* Let GetKeyState say whether a mouse button is down, as Windows does for real clicks. */
static void HoldButton(UINT message)
{
   BYTE state[256];
   int key;
   BYTE down = 0;
   switch(message)
   {
      case WM_LBUTTONDOWN: case WM_LBUTTONDBLCLK: down = 0x80; /* fall through */
      case WM_LBUTTONUP: key = VK_LBUTTON; break;
      case WM_RBUTTONDOWN: case WM_RBUTTONDBLCLK: down = 0x80; /* fall through */
      case WM_RBUTTONUP: key = VK_RBUTTON; break;
      case WM_MBUTTONDOWN: case WM_MBUTTONDBLCLK: down = 0x80; /* fall through */
      case WM_MBUTTONUP: key = VK_MBUTTON; break;
      default: return;
   }
   if(!GetKeyboardState(state)) return;
   state[key] = down;
   SetKeyboardState(state);
}

/* Windows answers questions about the mouse with the real one, which is on the desktop that is shown.
   Let it answer with what was posted instead. */
static void PointAt(const MSG* message)
{
   static HMODULE kept;
   POINT place;
   place.x = (short)LOWORD(message->lParam);
   place.y = (short)HIWORD(message->lParam);
   if(message->message != WM_MOUSEWHEEL && message->message != WM_MOUSEHWHEEL) ClientToScreen(message->hwnd, &place);
   pointer = place;
   HoldButton(message->message);
   /* From now on, this DLL has to stay until the program ends, also when the server has ended. */
   if(!kept && !GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_PIN, (LPCWSTR)Source, &kept)) return;
   Replace("GetCursorPos", (void*)(ULONG_PTR)CursorPos);
   Replace("GetMessagePos", (void*)(ULONG_PTR)MessagePos);
}

/* Windows calls this in the thread of a program, for each message that the program takes from its queue. */
__declspec(dllexport) LRESULT CALLBACK Hook(int code, WPARAM wparam, LPARAM lparam)
{
   static UINT use;
   if(!use) use = RegisterWindowMessageW(L"WindowsMCP.UseWindowStation");
   if(code == HC_ACTION && wparam == PM_REMOVE)
   {
      MSG* message = (MSG*)lparam;
      if(message->message >= WM_MOUSEFIRST && message->message <= WM_MOUSELAST) PointAt(message);
      /* Windows sends 0. Windows-MCP sends another number when its own pointer has left. */
      if(message->message == WM_MOUSELEAVE && message->wParam == 0) message->message = WM_NULL;
      if(use && message->message == use)
      {
         if(message->wParam) SetProcessWindowStation((HWINSTA)message->wParam);
         Report(message->hwnd);
         message->message = WM_NULL;
      }
   }
   return CallNextHookEx(NULL, code, wparam, lparam);
}

BOOL WINAPI Entry(HINSTANCE library, DWORD reason, LPVOID reserved)
{
   if(reason == DLL_PROCESS_ATTACH) DisableThreadLibraryCalls(library);
   return TRUE;
}
