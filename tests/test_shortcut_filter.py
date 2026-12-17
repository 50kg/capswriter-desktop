"""Exercise the overlay keyboard filter and session watcher without generating OS input."""
import ast
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHORTCUT = ROOT/'overlay/core/client/shortcut'
spec = importlib.util.spec_from_file_location('hold_gate_for_filter', SHORTCUT/'hold_gate.py')
gates = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gates)

VK = {162: 'ctrl_l', 164: 'alt_l', 9: 'tab'}


def load_manager_class():
    source = ast.parse((SHORTCUT/'shortcut_manager.py').read_text(encoding='utf-8'))
    cls = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == 'ShortcutManager')
    scope = {
        'KEYBOARD_MESSAGES': (0x100, 0x101, 0x104, 0x105), 'KEY_DOWN_MESSAGES': (0x100, 0x104),
        'KEY_UP_MESSAGES': (0x101, 0x105),
        'KeyMapper': types.SimpleNamespace(vk_to_name=lambda vk: VK.get(vk, str(vk)), name_to_key=lambda name: name),
        'keyboard': types.SimpleNamespace(KeyCode=types.SimpleNamespace(from_vk=lambda vk: 'vk%d' % vk)),
        'logger': types.SimpleNamespace(info=lambda *a: None, exception=lambda *a: None),
    }
    tree = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), cls],
                      type_ignores=[])
    exec(compile(ast.fix_missing_locations(tree), 'overlay-shortcut-manager', 'exec'), scope)
    return scope['ShortcutManager']


class Clock:
    def __init__(self): self.now = 0; self.timers = []
    def factory(self, delay, callback):
        clock = self
        class Timer:
            def start(self): self.due = clock.now+delay; self.active = True; clock.timers.append(self)
            def cancel(self): self.active = False
        timer = Timer(); timer.callback = callback
        return timer
    def advance(self, seconds):
        self.now += seconds
        for timer in list(self.timers):
            if timer.active and timer.due <= self.now:
                timer.active = False; timer.callback()


class Task:
    def __init__(self, key):
        self.is_recording = False; self.starts = 0; self.finishes = 0; self.cancels = 0
        self.shortcut = types.SimpleNamespace(key=key, hold_mode=True, suppress=False)
    def launch(self): self.is_recording = True; self.starts += 1
    def finish(self): self.is_recording = False; self.finishes += 1
    def cancel(self): self.is_recording = False; self.cancels += 1


class Suppressed(Exception):
    pass


def suppress():
    raise Suppressed()


class FilterTests(unittest.TestCase):
    def setUp(self):
        self.sent = []; self.clock = Clock()
        manager = load_manager_class().__new__(load_manager_class())
        manager._hold_events = ThreadPoolExecutor(max_workers=1); manager._pool = ThreadPoolExecutor(max_workers=1)
        manager._neutralized_modifiers = set(); manager._mask_on_release = set()
        manager.tasks = {'alt_l': Task('alt_l'), 'ctrl_l': Task('ctrl_l')}
        manager._emulator = types.SimpleNamespace(_keyboard_controller=types.SimpleNamespace(
            release=lambda key: self.sent.append(('release', key)), press=lambda key: self.sent.append(('press', key)),
            tap=lambda key: self.sent.append(('tap', key))))
        manager.keyboard_listener = types.SimpleNamespace(suppress_event=suppress)
        manager._check_emulating = lambda *a: False; manager._check_restoring = lambda *a: False
        manager._hold_gate = gates.HoldGate(timer_factory=self.clock.factory, on_activate=manager._on_hold_activate,
                                            on_cancel=manager._restore_hold_modifier,
                                            on_release=manager._release_hold_modifier)
        self.manager = manager; self.hook = manager.create_keyboard_filter()
        self.addCleanup(manager._hold_events.shutdown); self.addCleanup(manager._pool.shutdown)

    def event(self, vk, pressed, injected=False):
        return self.hook(0x100 if pressed else 0x101, types.SimpleNamespace(vkCode=vk, flags=0x10 if injected else 0))

    def drain(self):
        self.manager._hold_events.submit(lambda: None).result(2)

    def test_alt_dictation_never_shows_a_solitary_alt_to_the_window(self):
        self.event(164, True); self.drain(); self.clock.advance(.31)
        self.assertEqual(self.sent, [('tap', 'vk232'), ('release', 'alt_l')])
        self.assertTrue(self.manager.tasks['alt_l'].is_recording)
        self.event(164, True); self.drain()                      # 键盘自动重复照常放行
        with self.assertRaises(Suppressed):                      # 物理松开被“空键 + 松开”替换
            self.event(164, False)
        self.drain()
        self.assertEqual(self.sent[2:], [('tap', 'vk232'), ('release', 'alt_l')])
        self.assertEqual(self.manager.tasks['alt_l'].finishes, 1)
        self.assertFalse(self.manager._mask_on_release); self.assertFalse(self.manager._hold_gate.down)

    def test_short_alt_tap_and_ctrl_keep_native_behaviour(self):
        self.event(164, True); self.event(164, False); self.drain(); self.clock.advance(1)
        self.assertEqual(self.sent, []); self.assertEqual(self.manager.tasks['alt_l'].starts, 0)
        self.event(162, True); self.drain(); self.clock.advance(.31); self.event(162, False); self.drain()
        self.assertEqual(self.sent, [('release', 'ctrl_l')])
        self.assertEqual(self.manager.tasks['ctrl_l'].finishes, 1)

    def test_failed_injection_leaves_the_physical_release_alone(self):
        self.event(164, True); self.drain(); self.clock.advance(.31)
        def broken(key): raise OSError('SendInput refused')
        self.manager._emulator._keyboard_controller.tap = broken
        self.assertTrue(self.event(164, False)); self.drain()
        self.assertEqual(self.manager.tasks['alt_l'].finishes, 1)

    def test_watcher_recovers_once_after_a_real_absence_only(self):
        class Waits:
            def __init__(self, count): self.left = count
            def wait(self, seconds):
                self.left -= 1; return self.left < 0
            def is_set(self): return False
        cases = (([True, False, False, False, True, True], 1), ([True, False, True, True], 0),
                 ([False, False, True, False, False, False, True], 2))
        for readings, expected in cases:
            with self.subTest(readings=readings):
                feed = iter(readings); recovered = []
                self.manager._session_stop = Waits(len(readings))
                self.manager._input_desktop_active = lambda: next(feed)
                self.manager._recover_after_secure_desktop = lambda: recovered.append(1)
                self.manager._watch_session()
                self.assertEqual(len(recovered), expected)

    def test_recovery_clears_state_and_reinstalls_listeners(self):
        stopped = []; started = []
        self.manager._session_stop = types.SimpleNamespace(is_set=lambda: False)
        self.manager._hold_gate.key_down('vk:91'); self.manager._hold_gate.key_down('vk:76')
        self.manager._mask_on_release = {'alt_l'}; self.manager._neutralized_modifiers = {'alt_l'}
        self.manager.keyboard_listener = types.SimpleNamespace(stop=lambda: stopped.append('k'), join=lambda t: None)
        self.manager.mouse_listener = types.SimpleNamespace(stop=lambda: stopped.append('m'), join=lambda t: None)
        self.manager._start_listeners = lambda: started.append(1)
        self.manager._recover_after_secure_desktop()
        self.assertEqual(stopped, ['k', 'm']); self.assertEqual(started, [1])
        self.assertFalse(self.manager._hold_gate.down)
        self.assertFalse(self.manager._mask_on_release); self.assertFalse(self.manager._neutralized_modifiers)
        task = self.manager.tasks['ctrl_l']
        self.manager._hold_gate.key_down('ctrl_l', task); self.clock.advance(.31)
        self.assertTrue(task.is_recording)


if __name__ == '__main__':
    unittest.main()
