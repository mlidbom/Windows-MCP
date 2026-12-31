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

/* Windows calls this in the thread of a program, for each message that the program takes from its queue. */
__declspec(dllexport) LRESULT CALLBACK Hook(int code, WPARAM wparam, LPARAM lparam)
{
   static UINT use;
   if(!use) use = RegisterWindowMessageW(L"WindowsMCP.UseWindowStation");
   if(code == HC_ACTION && wparam == PM_REMOVE)
   {
      MSG* message = (MSG*)lparam;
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
