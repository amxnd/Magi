import ctypes
import subprocess  
import sys         
import time     
from ctypes import wintypes  
from pywinauto import Desktop    

MAGI = {
    "MELCHIOR-1":  "Claude_pzs8sxrjxfjjc!Claude",
    "BALTHASAR-2": "com.google.gemini.windows",
    "CASPER-3":    "OpenAI.Codex_2p2nqsd0c76g0!App",
}

WINDOW_TITLES = {
    "MELCHIOR-1":  "Claude",
    "BALTHASAR-2": "Gemini",
    "CASPER-3":    "ChatGPT",
}

WINDOW_TIMEOUT = 10
PAUSE_BETWEEN_LAUNCHES = 0.2

def get_work_area():
    ctypes.windll.user32.SetProcessDPIAware()  
    rect = wintypes.RECT()
    SPI_GETWORKAREA = 48                        
    ctypes.windll.user32.SystemParametersInfoW(
        SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
    )
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def find_window(title):
    for win in Desktop(backend="win32").windows():
        if win.window_text() == title:
            return win
    return None  


def wait_for_window(title):
    give_up_at = time.time() + WINDOW_TIMEOUT
    while time.time() < give_up_at:       
        win = find_window(title)
        if win is not None:
            return win
        time.sleep(0.5)               
    return None

def get_invisible_border(win):
    outer = win.rectangle()                  #
    visible = wintypes.RECT()              
    DWMWA_EXTENDED_FRAME_BOUNDS = 9         
    result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(win.handle),
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(visible),
        ctypes.sizeof(visible),
    )
    if result != 0:                      
        return 0, 0, 0, 0                  
    return (
        visible.left - outer.left,
        visible.top - outer.top,
        outer.right - visible.right,
        outer.bottom - visible.bottom,
    )

def place_window(win, x, y, width, height):
    win.restore()
    left, top, right, bottom = get_invisible_border(win)
    win.move_window(
        x - left,
        y - top,
        width + left + right,
        height + top + bottom,
    )

def launch_app(name, app_id):
    print(f"Booting {name}...")
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])

def main():
    if len(sys.argv) < 2:
        print('Usage: python magi.py "your question here"')
        return
    
    prompt = sys.argv[1]
    print(f"Prompt received: {prompt}")

    for name, app_id in MAGI.items():
        launch_app(name, app_id)
        time.sleep(PAUSE_BETWEEN_LAUNCHES)

    area_x, area_y, area_w, area_h = get_work_area()
    column_width = area_w // 3

    for i, name in enumerate(MAGI):
        title = WINDOW_TITLES[name]
        win = wait_for_window(title)

        if win is None:
            print(f"[!] {name}: no window titled '{title}' found. "
                  f"Run list_windows.py to check the title.")
            continue                

        place_window(win, area_x + i * column_width, area_y, column_width, area_h)
        print(f"{name} placed in column {i + 1}")

main()
