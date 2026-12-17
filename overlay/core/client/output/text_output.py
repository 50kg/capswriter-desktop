# coding: utf-8
"""
文本输出模块

提供 TextOutput 类用于将识别结果输出到当前窗口。
"""

from __future__ import annotations

import asyncio
import platform
from typing import Optional
import re

import keyboard
import pyclip
from pynput import keyboard as pynput_keyboard

from config_client import ClientConfig as Config
from core.tools.window_detector import get_active_window_info
from . import logger
from .live_input import LiveInput
from .input_target import InputTarget


# 语义字符计数模式：匹配中文字、英文单词、数字
# 中文字（含日韩等）各算 1 个语义单元，英文连续字母算 1 个，连续数字算 1 个
_SEMANTIC_UNIT_RE = re.compile(
    r'[一-鿿㐀-䶿豈-﫿]'
    r'|[a-zA-Z]+'
    r'|\d+'
)


# 输入框对 Windows 辅助功能接口不可见的程序（运行环境的个人配置里没有这一项时的默认值）
_UNVERIFIED_PASTE_APPS = ('Weixin.exe',)


def count_semantic_units(text: str) -> int:
    """计算语义字符数：中文字=1，英文单词=1，数字=1"""
    return len(_SEMANTIC_UNIT_RE.findall(text))



class TextOutput:
    """
    文本输出器

    提供文本输出功能，支持模拟打字和粘贴两种方式。
    """

    def __init__(self):
        self.target = InputTarget()
        self.live = LiveInput()
        self.live.configure_shortcuts(Config.shortcuts)
        from core.client.ui import status_bridge
        status_bridge.live_input(self.live.available)
        from voice_settings import shortcut_hint
        status_bridge.preferences(shortcut_hint(Config.shortcuts), getattr(Config, 'voice_settings', {}),
                                  Config.mic_seg_duration, Config.mic_seg_overlap)
        logger.info('输入框分段预览：%s', '已启用' if self.live.available else '编辑保护不可用，保持结束后输入')

    @staticmethod
    def strip_punc(text: str) -> str:
        """
        消除末尾最后一个标点

        语义字符数不超过 trash_punc_thresh 时去除末尾标点，
        超过时保留标点（长句正常说话场景）。
        在 trash_punc_apps 指定的应用中，不受阈值限制，必定去除。

        Args:
            text: 原始文本

        Returns:
            处理后的文本
        """
        if not text or not Config.trash_punc:
            return text

        # 检查是否在强制去标点的应用中
        force_strip = False
        if Config.trash_punc_apps:
            process_name = get_active_window_info().get('process_name', '').lower()
            if any(app.lower() == process_name for app in Config.trash_punc_apps):
                force_strip = True

        if not force_strip and Config.trash_punc_thresh > 0 and count_semantic_units(text) > Config.trash_punc_thresh:
            return text

        clean_text = re.sub(f"(?<=.)[{Config.trash_punc}]$", "", text)
        return clean_text

    async def output(self, text: str, paste: Optional[bool] = None) -> bool:
        """
        输出识别结果

        根据配置选择使用模拟打字或粘贴方式输出文本。

        Args:
            text: 要输出的文本
            paste: 是否使用粘贴方式（None 表示使用配置值）
        """
        if not text:
            return True
        delivered = await self._deliver(text, paste=paste)
        if not delivered:
            self.copy_fallback(text)
        return delivered

    def copy_fallback(self, text):
        """Copy the complete final result; never send a paste shortcut here."""
        from core.client.ui import status_bridge
        if not text:
            return False
        try:
            pyclip.copy(text)
            status_bridge.output_destination('clipboard')
            logger.info('未确认输入到文本框，完整识别结果已复制到剪贴板。')
            return True
        except Exception:
            status_bridge.error('识别已完成，但无法复制到剪贴板；可从托盘复制结果。')
            logger.exception('无法保存识别结果到剪贴板')
            return False

    async def replace_preview(self, delete, suffix, started_at, paste=None, final=False):
        return await self._deliver(suffix, paste=paste, delete=delete, started_at=started_at, final=final)

    def _unverifiable(self, snapshot):
        """A listed program whose text box can be neither detected nor read back."""
        try:
            process_name = get_active_window_info().get('process_name', '')
        except Exception:
            return False
        apps = getattr(Config, 'unverified_paste_apps', _UNVERIFIED_PASTE_APPS)
        return self.target.unverifiable(snapshot, process_name, apps)

    async def _deliver(self, text, paste=None, delete=0, started_at=None, final=True):
        """True: text is in the target. False: it is not. None: preview skipped, final still due."""
        from core.client.ui import status_bridge
        before = await self.target.snapshot()
        attempts = 1
        unverifiable = self._unverifiable(before)
        # Web-based windows answer with a bare page until their accessibility tree
        # exists; give them a moment before concluding there is no text box.
        for pause in (.25, .45):
            if unverifiable or not self.target.uncertain(before):
                break
            await asyncio.sleep(pause)
            before = await self.target.snapshot()
            unverifiable = self._unverifiable(before)
            attempts += 1
        # An absent, read-only or unconfirmed target gets no keys at all.
        if not unverifiable and before.get('editable') is not True:
            self._explain('没有检测到可输入的文本框', before, attempts)
            return False
        if self.live.available and before.get('foreground') != self.live.user32.GetForegroundWindow():
            self._explain('检测期间前台窗口发生变化', before, attempts)
            return False
        if started_at is not None and not self.live.permitted(started_at):
            self._explain('录音期间有按键、点击或切换窗口，已暂停自动输入', before, attempts)
            return False
        if unverifiable:
            # Nothing can be revised or confirmed here: one paste of the final result.
            if not final:
                return None
            if delete:
                self._explain('无法在检测不到输入框的程序里修订已输入的文字', before, attempts)
                return False
            return self._paste_unverified(text)
        paste = Config.paste if paste is None else paste
        if delete:
            controller = pynput_keyboard.Controller()
            for _ in range(delete):
                controller.tap(pynput_keyboard.Key.backspace)
        if paste and text:
            delivered = await self._paste_text(text, before)
        else:
            if text:
                self._type_text(text)
            delivered = await self._confirm(before, text)
        if delivered:
            status_bridge.output_destination('input')
        else:
            self._explain('已发送输入，但没能确认文字出现在文本框', before, attempts)
        return delivered

    @staticmethod
    def _explain(reason, snapshot, attempts=1):
        """Record why text was not typed. Only the kind of target, never its content."""
        try:
            process_name = get_active_window_info().get('process_name', '')
        except Exception:
            process_name = ''
        logger.info('未自动输入：%s（程序=%s 控件=%s 可编辑=%s 可读=%s 检测次数=%d）',
                    reason, process_name or '未知',
                    (snapshot.get('controlType') or '无').replace('ControlType.', ''),
                    snapshot.get('editable'), snapshot.get('readable'), attempts)

    async def _confirm(self, before, expected):
        for pause in (.08, .12, .3):
            await asyncio.sleep(pause)
            after = await self.target.snapshot(expected)
            if self.target.confirmed(before, after):
                return True
            if after.get('foreground') != before.get('foreground'):
                break
        return False

    async def _paste_text(self, text: str, before) -> bool:
        """
        通过粘贴方式输出文本

        Args:
            text: 要粘贴的文本
        """
        logger.debug(f"使用粘贴方式输出文本，长度: {len(text)}")

        if Config.restore_clip and not self.target.clipboard_is_plain_text():
            # Keep non-text and formatted clipboard data intact during normal input.
            self._type_text(text)
            return await self._confirm(before, text)

        # 保存剪贴板
        try:
            temp = pyclip.paste().decode('utf-8')
        except Exception:
            temp = ''

        # 复制结果
        pyclip.copy(text)

        self._send_paste()

        # 还原剪贴板
        delivered = await self._confirm(before, text)
        if Config.restore_clip and delivered:
            # Preserve a clipboard update made by the user while awaiting receipt.
            try:
                unchanged = pyclip.paste().decode('utf-8') == text
            except Exception:
                unchanged = False
            if unchanged:
                pyclip.copy(temp)
            logger.debug("剪贴板已恢复")
        return delivered

    @staticmethod
    def _send_paste() -> None:
        """粘贴结果（使用 pynput 模拟 Ctrl+V）"""
        controller = pynput_keyboard.Controller()
        if platform.system() == 'Darwin':
            # macOS: Command+V
            with controller.pressed(pynput_keyboard.Key.cmd):
                controller.tap('v')
        else:
            # Windows/Linux: Ctrl+V
            with controller.pressed(pynput_keyboard.Key.ctrl):
                controller.tap('v')
        logger.debug("已发送粘贴命令 (Ctrl+V)")

    def _paste_unverified(self, text: str) -> bool:
        """
        向检测不到输入框的程序粘贴最终结果

        无法确认文字是否进入输入框，所以结果留在剪贴板：
        万一焦点不在输入框，用户仍可自己 Ctrl+V。
        """
        from core.client.ui import status_bridge
        try:
            pyclip.copy(text)
        except Exception:
            logger.exception('无法把识别结果放进剪贴板，未发送粘贴')
            return False
        self._send_paste()
        status_bridge.output_destination('input')
        logger.info('目标程序的输入框无法检测，已直接粘贴；结果同时保留在剪贴板。')
        return True

    def _type_text(self, text: str) -> None:
        """
        通过模拟打字方式输出文本

        使用 keyboard.write 替代 pynput.keyboard.Controller.type()，
        避免与中文输入法冲突。

        Args:
            text: 要输出的文本
        """
        logger.debug(f"使用打字方式输出文本，长度: {len(text)}")
        keyboard.write(text)
