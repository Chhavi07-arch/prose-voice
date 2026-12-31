#!/usr/bin/env python3
"""Floating always-on-top controller for Prose Voice. Standard library only."""
import importlib.util
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location('prose_voice', os.path.join(HERE, 'prose_voice.py'))
pv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pv)

POLL_MS = 500
RATE_MIN, RATE_MAX = 80, 400


def build_actions():
    """Non-GUI actions shared by the window and tests. Each returns nothing and never raises."""
    def stop():
        pv.next_generation()
        pv.send_control('stop')

    def pause():
        pv.send_control('pause')

    def resume():
        pv.send_control('resume')

    def set_enabled(value):
        data = pv.config()
        data['enabled'] = bool(value)
        pv.save_config(data)
        if not value:
            stop()

    def set_voice(name):
        data = pv.config()
        if name:
            data['voice'] = name
        else:
            data.pop('voice', None)
        pv.save_config(data)

    def set_rate(value):
        try:
            value = int(round(float(value)))
        except (TypeError, ValueError):
            return
        data = pv.config()
        data['rate'] = max(RATE_MIN, min(RATE_MAX, value))
        pv.save_config(data)

    return {'stop': stop, 'pause': pause, 'resume': resume, 'set_enabled': set_enabled,
            'set_voice': set_voice, 'set_rate': set_rate, 'speak_clipboard': pv.speak_clipboard,
            'status': pv.read_status}


def apply_mac_window_style(root):
    """Make the panel a floating utility window that shows on every desktop Space
    and above full-screen apps. Silently skipped on non-macOS Tk builds."""
    try:
        root.tk.call('::tk::unsupported::MacWindowStyle', 'style', root, 'utility',
                     'closeBox collapseBox canJoinAllSpaces')
        return True
    except Exception:
        return False


def main():
    import tkinter as tk
    from tkinter import ttk

    actions = build_actions()
    root = tk.Tk()
    root.title('Prose Voice')
    root.resizable(False, False)
    try:
        root.attributes('-topmost', True)
    except tk.TclError:
        pass
    apply_mac_window_style(root)
    root.configure(padx=12, pady=10)

    status_var = tk.StringVar(value='Starting…')
    pause_label = tk.StringVar(value='Pause')
    narration_label = tk.StringVar(value='Narration: On')
    rate_label = tk.StringVar()
    state = {'paused': False, 'enabled': True, 'last': 'none'}

    def refresh():
        info = actions['status']()
        state['enabled'] = info['enabled'] is not False
        state['last'] = info['last_event']
        state['paused'] = info['last_event'] == 'paused'
        pause_label.set('Resume' if state['paused'] else 'Pause')
        narration_label.set('Narration: On' if state['enabled'] else 'Narration: Off')
        status_var.set('Last: ' + info['last_event'].replace('_', ' '))
        root.after(POLL_MS, refresh)

    def on_pause():
        (actions['resume'] if state['paused'] else actions['pause'])()
        root.after(100, refresh_once)

    def refresh_once():
        info = actions['status']()
        state['paused'] = info['last_event'] == 'paused'
        pause_label.set('Resume' if state['paused'] else 'Pause')

    def on_toggle():
        actions['set_enabled'](not state['enabled'])
        state['enabled'] = not state['enabled']
        narration_label.set('Narration: On' if state['enabled'] else 'Narration: Off')

    def on_clipboard():
        status_var.set('Reading clipboard…')
        threading.Thread(target=actions['speak_clipboard'], daemon=True).start()

    buttons = ttk.Frame(root)
    buttons.grid(row=0, column=0, columnspan=2, sticky='ew')
    ttk.Button(buttons, text='Stop', command=actions['stop'], width=8).grid(row=0, column=0, padx=(0, 4))
    ttk.Button(buttons, textvariable=pause_label, command=on_pause, width=8).grid(row=0, column=1, padx=4)
    ttk.Button(buttons, textvariable=narration_label, command=on_toggle, width=14).grid(row=0, column=2, padx=(4, 0))
    ttk.Button(root, text='Speak clipboard', command=on_clipboard).grid(row=1, column=0, columnspan=2, sticky='ew', pady=(8, 4))

    ttk.Label(root, text='Voice').grid(row=2, column=0, sticky='w', pady=(6, 0))
    voice_var = tk.StringVar(value=pv.config().get('voice', ''))
    voice_box = ttk.Combobox(root, textvariable=voice_var, state='readonly', width=22)
    voice_box.grid(row=2, column=1, sticky='ew', pady=(6, 0))
    voice_box.bind('<<ComboboxSelected>>', lambda _e: actions['set_voice'](voice_var.get()))

    def load_voices():
        names = pv.voices()
        root.after(0, lambda: voice_box.configure(values=[''] + names))
    threading.Thread(target=load_voices, daemon=True).start()

    ttk.Label(root, text='Speed').grid(row=3, column=0, sticky='w', pady=(6, 0))
    rate_frame = ttk.Frame(root)
    rate_frame.grid(row=3, column=1, sticky='ew', pady=(6, 0))
    rate_val = pv.config().get('rate', 190)
    rate_var = tk.DoubleVar(value=rate_val if isinstance(rate_val, int) else 190)
    rate_label.set(str(int(rate_var.get())))

    def on_rate(value):
        rate_label.set(str(int(round(float(value)))))
    scale = ttk.Scale(rate_frame, from_=RATE_MIN, to=RATE_MAX, variable=rate_var, command=on_rate, length=140)
    scale.grid(row=0, column=0)
    scale.bind('<ButtonRelease-1>', lambda _e: actions['set_rate'](rate_var.get()))
    ttk.Label(rate_frame, textvariable=rate_label, width=4).grid(row=0, column=1, padx=(6, 0))

    ttk.Label(root, textvariable=status_var, foreground='#666').grid(row=4, column=0, columnspan=2, sticky='w', pady=(10, 0))
    ttk.Label(root, text='Space: pause/resume · Esc: stop · ⌘⇧V: speak clipboard', foreground='#999').grid(row=5, column=0, columnspan=2, sticky='w')

    root.bind('<space>', lambda _e: on_pause())
    root.bind('<Escape>', lambda _e: actions['stop']())
    root.bind('<Command-Shift-V>', lambda _e: on_clipboard())
    root.bind('<Command-Shift-v>', lambda _e: on_clipboard())

    refresh()
    root.mainloop()


if __name__ == '__main__':
    main()
