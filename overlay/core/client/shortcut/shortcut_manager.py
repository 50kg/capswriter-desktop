# coding: utf-8
"""
快捷键管理器（重构版）

统一管理多个快捷键，处理键盘和鼠标事件，支持：
1. 多快捷键并发处理
2. 防止不同按键互相干扰
3. restore 功能的防自捕获逻辑
4. hold_mode 和 click_mode 支持
"""
from __future__ import annotations
import ctypes
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Dict, List, Optional

from pynput import keyboard, mouse

from . import logger
from core.client.shortcut.key_mapper import *
from core.client.shortcut.key_mapper import KeyMapper
from core.client.shortcut.emulator import ShortcutEmulator
from core.client.shortcut.event_handler import ShortcutEventHandler
from core.client.shortcut.task import ShortcutTask
from core.client.shortcut.hold_gate import HoldGate

if TYPE_CHECKING:
    from core.client.shortcut.shortcut_config import Shortcut
    from core.client.state import ClientState
    from core.client.app import CapsWriterClient



class ShortcutManager:
    """
    快捷键管理器

    统一管理多个快捷键，使用 pynput 监听键盘和鼠标事件。
    所有事件处理都在 win32_event_filter 中完成，确保高性能和低延迟。
    """

    def __init__(self, app: CapsWriterClient, shortcuts: List[Shortcut]):
        """
        初始化快捷键管理器

        Args:
            app: 客户端 App 实例
            shortcuts: 快捷键配置列表
        """
        self.app = app
        self.shortcuts = shortcuts

        # 监听器
        self.keyboard_listener: Optional[keyboard.Listener] = None
        self.mouse_listener: Optional[mouse.Listener] = None

        # 快捷键任务映射（key -> ShortcutTask）
        self.tasks: Dict[str, ShortcutTask] = {}

        # 线程池
        self._pool = ThreadPoolExecutor(max_workers=4)
        # Never block the Windows hook on a gate lock or synthesized input.
        # One worker preserves physical event order for every hold key.
        self._hold_events = ThreadPoolExecutor(max_workers=1, thread_name_prefix='VoiceHoldEvents')

        # 按键模拟器
        self._emulator = ShortcutEmulator()

        # 按键恢复状态追踪
        self._restoring_keys = set()

        # 事件处理器
        self._event_handler = ShortcutEventHandler(self.tasks, self._pool, self._emulator)

        # 初始化快捷键任务
        self._neutralized_modifiers = set()
        # Alt keys that started dictation and still need a disguised release.
        self._mask_on_release = set()
        self._session_stop = threading.Event()
        self._session_thread = None
        self._hold_gate = HoldGate(delay=.3, can_start=lambda: not self.state.recording,
                                   on_activate=self._on_hold_activate,
                                   on_cancel=self._restore_hold_modifier,
                                   on_release=self._release_hold_modifier,
                                   is_down=self._physically_down)
        self._init_tasks()

    @property
    def state(self) -> ClientState:
        """快捷访问状态单例"""
        return self.app.state

    def _init_tasks(self) -> None:
        """初始化所有快捷键任务"""
        from config_client import ClientConfig as Config

        for shortcut in self.shortcuts:
            if not shortcut.enabled:
                continue

            task = ShortcutTask(self.app, shortcut)
            task._manager_ref = lambda: self  # 弱引用，用于回调
            task.pool = self._pool
            task.threshold = shortcut.get_threshold(Config.threshold)
            self.tasks[shortcut.key] = task

    # ========== 监听器创建 ==========

    # A solitary Alt press-and-release activates the window menu (Electron, Chrome,
    # classic menu bars) and takes keyboard focus away from the text box. An
    # unassigned key sent while Alt is still down makes the press non-solitary.
    _MENU_KEYS = ('alt_l', 'alt_gr')
    _MASK_VK = 0xE8

    def _send_menu_mask(self):
        self._emulator._keyboard_controller.tap(keyboard.KeyCode.from_vk(self._MASK_VK))

    def _release_menu_key(self, name):
        """Replace a physical Alt release by mask + injected release. True if done."""
        try:
            self._send_menu_mask()
            self._emulator._keyboard_controller.release(KeyMapper.name_to_key(name))
            return True
        except Exception:
            # Leave the physical release untouched; a listener must never fail here.
            return False

    @staticmethod
    def _physically_down(name):
        """System key state for keys that are not shortcuts; None when unknown."""
        if not name.startswith('vk:'):
            return None
        return bool(ctypes.windll.user32.GetAsyncKeyState(int(name[3:])) & 0x8000)

    def _on_hold_activate(self, name):
        # All pass-through modifiers keep their normal behavior. During dictation,
        # neutralize held modifiers so generated edits remain plain text edits.
        if name in ('ctrl_l', 'ctrl_r', 'shift_l', 'shift_r', 'alt_l', 'alt_gr'):
            if name in self._MENU_KEYS:
                self._mask_on_release.add(name)
                self._send_menu_mask()
            self._emulator._keyboard_controller.release(KeyMapper.name_to_key(name))
            self._neutralized_modifiers.add(name)

    def _restore_hold_modifier(self, name):
        # A physical C/V/click after activation must still see its original modifier.
        if name in self._neutralized_modifiers:
            if name in self._hold_gate.down:
                self._emulator._keyboard_controller.press(KeyMapper.name_to_key(name))
            self._neutralized_modifiers.discard(name)

    def _release_hold_modifier(self, name):
        # The physical key-up follows this callback; never synthesize a new press.
        self._neutralized_modifiers.discard(name)

    def _handle_hold_event(self, name, pressed, task=None, mouse=False):
        if pressed:
            self._hold_gate.key_down(name, task)
        else:
            entry = self._hold_gate.key_up(name)
            if task and entry and not entry['started'] and task.shortcut.suppress:
                replay = self._emulator.emulate_mouse_click if mouse else self._emulator.emulate_key
                self._pool.submit(replay, task.shortcut.key)

    def create_keyboard_filter(self):
        def win32_event_filter(msg, data):
            if msg not in KEYBOARD_MESSAGES:
                return True
            # Our paste/backspace and other injected input must never trigger recording.
            key_name = KeyMapper.vk_to_name(data.vkCode)
            if self._check_emulating(key_name, msg) or self._check_restoring(key_name, msg):
                return True
            if getattr(data, 'flags', 0) & 0x10:
                return True
            task = self.tasks.get(key_name)
            hold = task is not None and task.shortcut.hold_mode
            event_name = key_name if task else 'vk:' + str(data.vkCode)
            self._hold_events.submit(self._handle_hold_event, event_name,
                                     msg in KEY_DOWN_MESSAGES, task if hold else None)
            # Dictation was started by this Alt key: its release must not open a menu.
            if msg in KEY_UP_MESSAGES and key_name in self._mask_on_release:
                self._mask_on_release.discard(key_name)
                if self._release_menu_key(key_name) and self.keyboard_listener:
                    self.keyboard_listener.suppress_event()
            if task is None:
                return True
            if not hold:
                if msg in KEY_DOWN_MESSAGES:
                    self._event_handler.handle_keydown(key_name, task)
                else:
                    self._event_handler.handle_keyup(key_name, task)
            # Modifier hold keys pass through, preserving ordinary Ctrl+C / Ctrl+V.
            if task.shortcut.suppress and self.keyboard_listener:
                self.keyboard_listener.suppress_event()
            return True
        return win32_event_filter

    def create_mouse_filter(self):
        """创建鼠标事件过滤器"""
        def win32_event_filter(msg, data):
            if getattr(data, 'flags', 0) & 1:
                if msg in MOUSE_MESSAGES:
                    injected_button = 'x1' if (data.mouseData >> 16) & 0xFFFF == XBUTTON1 else 'x2'
                    self._check_emulating(injected_button, msg, is_mouse=True)
                return True
            if msg in (0x201, 0x204, 0x207, 0x20A, 0x20E):
                self._hold_events.submit(self._hold_gate.interrupt)
            if msg not in MOUSE_MESSAGES:
                return True

            # 获取按键标识
            xbutton = (data.mouseData >> 16) & 0xFFFF
            button_name = 'x1' if xbutton == XBUTTON1 else 'x2'

            # 防自捕获检查
            if self._check_emulating(button_name, msg, is_mouse=True):
                return True

            # 查找匹配的快捷键
            if button_name not in self.tasks:
                return True

            task = self.tasks[button_name]

            name = 'mouse:' + button_name
            if task.shortcut.hold_mode:
                self._hold_events.submit(self._handle_hold_event, name,
                                         msg == WM_XBUTTONDOWN, task, True)
            elif msg == WM_XBUTTONDOWN:
                self._hold_events.submit(self._hold_gate.interrupt)
                self._event_handler.handle_keydown(button_name, task)
            elif msg == WM_XBUTTONUP:
                self._handle_mouse_keyup(button_name, task)

            # 阻塞事件
            if task.shortcut.suppress and self.mouse_listener:
                self.mouse_listener.suppress_event()

            return True

        return win32_event_filter

    def _handle_mouse_keyup(self, button_name: str, task) -> None:
        """处理鼠标按键释放事件"""
        # 单击模式
        if not task.shortcut.hold_mode:
            if task.pressed:
                task.pressed = False
                task.released = True
                task.event.set()
            return

        # 长按模式
        if not task.is_recording:
            return

        duration = time.time() - task.recording_start_time
        logger.debug(f"[{button_name}] 松开按键，持续时间: {duration:.3f}s")

        if duration < task.threshold:
            task.cancel()
            if task.shortcut.suppress:
                logger.debug(f"[{button_name}] 安排异步补发鼠标按键")
                self._pool.submit(self._emulator.emulate_mouse_click, button_name)
        else:
            task.finish()

    # ========== 按键恢复管理 ==========

    def schedule_restore(self, key: str) -> None:
        """
        安排按键恢复（延迟执行，避免在事件处理中阻塞）

        Args:
            key: 要恢复的按键

        注意：标志清除只在按键释放事件中处理（_check_restoring），
        避免在线程中提前清除导致主线程收到重复消息。
        """
        from pynput import keyboard

        self._restoring_keys.add(key)

        def do_restore():
            import time
            time.sleep(0.05)  # 延迟 50ms
            if key == 'caps_lock':
                controller = keyboard.Controller()
                controller.press(keyboard.Key.caps_lock)
                controller.release(keyboard.Key.caps_lock)

        self._pool.submit(do_restore)

    def is_restoring(self, key: str) -> bool:
        """检查是否正在恢复指定按键"""
        return key in self._restoring_keys

    def clear_restoring_flag(self, key: str) -> None:
        """清除恢复标志"""
        self._restoring_keys.discard(key)

    # ========== 防自捕获检查 ==========

    def _check_emulating(self, key_name: str, msg: int, is_mouse: bool = False) -> bool:
        """检查是否正在模拟按键"""
        if not self._emulator.is_emulating(key_name):
            return False

        # 松开时清除标志
        if is_mouse:
            if msg == WM_XBUTTONUP:
                self._emulator.clear_emulating_flag(key_name)
        else:
            if msg in (WM_KEYUP, WM_SYSKEYUP):
                self._emulator.clear_emulating_flag(key_name)

        return True  # 放行

    def _check_restoring(self, key_name: str, msg: int) -> bool:
        """检查是否正在恢复按键"""
        if not self.is_restoring(key_name):
            return False

        if msg in (WM_KEYUP, WM_SYSKEYUP):
            self.clear_restoring_flag(key_name)

        return True  # 放行

    # ========== 公共接口 ==========

    # ========== 锁屏 / 安全桌面恢复 ==========

    @staticmethod
    def _input_desktop_active() -> bool:
        """锁屏、UAC、Ctrl+Alt+Del 期间键盘属于安全桌面，此时返回 False"""
        user32 = ctypes.WinDLL('user32')
        user32.OpenInputDesktop.restype = ctypes.c_void_p
        handle = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if not handle:
            return False
        try:
            name = ctypes.create_unicode_buffer(64)
            needed = ctypes.c_ulong(0)
            if not user32.GetUserObjectInformationW(ctypes.c_void_p(handle), 2, name,
                                                    ctypes.sizeof(name), ctypes.byref(needed)):
                return True
            return name.value.lower() == 'default'
        finally:
            user32.CloseDesktop(ctypes.c_void_p(handle))

    def _watch_session(self) -> None:
        """解锁（或安全桌面关闭）后恢复按键监听，无需手动重启输入端"""
        away = 0
        reported = False
        while not self._session_stop.wait(1.0):
            try:
                if not self._input_desktop_active():
                    away += 1
                    continue
                # 连续两次以上确认离开过，排除偶发的读取失败
                if away >= 2:
                    self._recover_after_secure_desktop()
                away = 0
            except Exception:
                away = 0
                if not reported:
                    reported = True
                    logger.exception("锁屏恢复检查出错")

    def _recover_after_secure_desktop(self) -> None:
        logger.info("检测到解锁或安全桌面返回：重置按键状态并重装按键监听")
        # 在安全桌面上松开的按键没有被监听到，残留状态会让之后的长按全部失效
        self._hold_gate.reset()
        self._mask_on_release.clear()
        self._neutralized_modifiers.clear()
        for attr in ('keyboard_listener', 'mouse_listener'):
            listener = getattr(self, attr)
            setattr(self, attr, None)
            if listener:
                try:
                    listener.stop()
                    listener.join(1.0)
                except Exception:
                    pass
        if not self._session_stop.is_set():
            self._start_listeners()

    def start(self) -> None:
        """启动所有监听器"""
        self._start_listeners()

        if self._session_thread is None:
            self._session_thread = threading.Thread(
                target=self._watch_session, name='VoiceSessionWatch', daemon=True)
            self._session_thread.start()

        # 打印所有启用的快捷键
        for shortcut in self.shortcuts:
            if shortcut.enabled:
                mode = "长按" if shortcut.hold_mode else "单击"
                toggle = "可恢复" if shortcut.is_toggle_key() else "普通键"
                logger.info(f"  [{shortcut.key}] {mode}模式, 阻塞:{shortcut.suppress}, {toggle}")

    def _start_listeners(self) -> None:
        has_keyboard = any(s.type == 'keyboard' for s in self.shortcuts if s.enabled)
        has_mouse = any(s.type == 'mouse' or s.hold_mode for s in self.shortcuts if s.enabled)

        if has_keyboard:
            if self.keyboard_listener and self.keyboard_listener.is_alive():
                logger.debug("键盘监听器已在运行，跳过启动")
            else:
                self.keyboard_listener = keyboard.Listener(
                    win32_event_filter=self.create_keyboard_filter()
                )
                self.keyboard_listener.start()
                logger.info("键盘监听器已启动")

        if has_mouse:
            if self.mouse_listener and self.mouse_listener.is_alive():
                logger.debug("鼠标监听器已在运行，跳过启动")
            else:
                self.mouse_listener = mouse.Listener(
                    win32_event_filter=self.create_mouse_filter()
                )
                self.mouse_listener.start()
                logger.info("鼠标监听器已启动")

    def stop(self) -> None:
        """停止所有监听器和清理资源"""
        self._session_stop.set()
        self._hold_events.submit(self._hold_gate.close)
        if self.keyboard_listener:
            try:
                self.keyboard_listener.stop()
                logger.debug("键盘监听器已停止")
            except Exception:
                pass
            finally:
                self.keyboard_listener = None

        if self.mouse_listener:
            try:
                self.mouse_listener.stop()
                logger.debug("鼠标监听器已停止")
            except Exception:
                pass
            finally:
                self.mouse_listener = None

        # 取消所有任务
        for task in self.tasks.values():
            if task.is_recording:
                task.cancel()

        # 关闭线程池
        self._hold_events.shutdown(wait=False)
        self._pool.shutdown(wait=False)
        logger.debug("快捷键管理器线程池已关闭")
