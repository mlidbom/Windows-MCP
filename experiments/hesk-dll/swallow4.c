/* Experiment: as swallow3, and it reports which clipboard the process uses. It reads no content of any clipboard. */
#include <windows.h>

/* FNV-1a of the name of the window station of this process, and the sequence number of its clipboard, as properties of the window. */
static void Report(HWND window)
{
   WCHAR name[256];
   DWORD size = 0, hash = 2166136261u;
   int i;
   if(!GetUserObjectInformationW(GetProcessWindowStation(), UOI_NAME, name, sizeof(name), &size)) name[0] = 0;
   for(i = 0; name[i]; i++) hash = (hash ^ name[i]) * 16777619u;
   SetPropW(window, L"HeskExperiment.Sequence", (HANDLE)(ULONG_PTR)(GetClipboardSequenceNumber() + 1ull));
   SetPropW(window, L"HeskExperiment.Station", (HANDLE)(ULONG_PTR)hash);
}

__declspec(dllexport) LRESULT CALLBACK Hook(int code, WPARAM wparam, LPARAM lparam)
{
   static UINT use;
   if(!use) use = RegisterWindowMessageW(L"HeskExperiment.UseClipboardOf");
   if(code == HC_ACTION && wparam == PM_REMOVE) {
      MSG* m = (MSG*)lparam;
      /* Windows sends it with 0. One of ours has another value, and passes. */
      if(m->message == WM_MOUSELEAVE && m->wParam == 0) m->message = WM_NULL;
      if(use && m->message == use) {
         if(m->wParam) SetProcessWindowStation((HWINSTA)m->wParam);
         Report(m->hwnd);
         m->message = WM_NULL;
      }
   }
   return CallNextHookEx(NULL, code, wparam, lparam);
}
