import importlib.util
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('target_under_test',ROOT/'overlay/core/client/output/input_target.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.before=dict(readable=True,foreground=100,identity='editor-1',digest='before')
        self.after=dict(readable=True,foreground=100,identity='editor-1',digest='after',expectedPresent=True)
    def test_real_change_in_same_editor_is_confirmed(self):
        self.assertTrue(module.InputTarget.confirmed(self.before,self.after))
    def test_focus_changes_and_unreadable_targets_are_not_confirmed(self):
        for patch in [dict(foreground=101),dict(identity='editor-2'),dict(readable=False),
                      dict(digest='before'),dict(expectedPresent=False),dict(identity='')]:
            with self.subTest(patch=patch):
                self.assertFalse(module.InputTarget.confirmed(self.before,dict(self.after,**patch)))

    def test_only_generic_containers_are_asked_again(self):
        # 网页内核窗口的无障碍树未建好时只会答出页面或面板，值得稍后再问
        uncertain=module.InputTarget.uncertain
        for snapshot in [{},dict(controlType='ControlType.Document',editable=None),
                         dict(controlType='ControlType.Pane',editable=False)]:
            with self.subTest(snapshot=snapshot):self.assertTrue(uncertain(snapshot))
        for snapshot in [dict(controlType='ControlType.MenuItem',editable=False),
                         dict(controlType='ControlType.Button',editable=False),
                         dict(controlType='ControlType.Document',editable=True),
                         dict(controlType='ControlType.Edit',editable=True)]:
            with self.subTest(snapshot=snapshot):self.assertFalse(uncertain(snapshot))

    def test_listed_program_with_invisible_text_box_is_pasted_unverified(self):
        # 微信 4 不向辅助功能接口暴露任何控件：只答得出窗口，或有光标但读不回内容
        unverifiable=module.InputTarget.unverifiable
        apps=['Weixin.exe']
        for snapshot in [{},dict(controlType='ControlType.Window',editable=False,readable=False),
                         dict(controlType='ControlType.Pane',editable=False,readable=False),
                         dict(controlType='ControlType.Window',editable=True,readable=False)]:
            with self.subTest(snapshot=snapshot):
                self.assertTrue(unverifiable(snapshot,'weixin.exe',apps))
                self.assertTrue(unverifiable(snapshot,'Weixin.exe',apps))

    def test_other_programs_and_inspectable_targets_keep_the_strict_rule(self):
        unverifiable=module.InputTarget.unverifiable
        apps=['Weixin.exe']
        window=dict(controlType='ControlType.Window',editable=False,readable=False)
        self.assertFalse(unverifiable(window,'notepad.exe',apps))
        self.assertFalse(unverifiable(window,'',apps))
        self.assertFalse(unverifiable(window,'Weixin.exe',[]))
        # 能读回内容的输入框走正常的确认流程；明确不是文本框的控件不粘贴
        for snapshot in [dict(controlType='ControlType.Edit',editable=True,readable=True),
                         dict(controlType='ControlType.Button',editable=False,readable=False),
                         dict(controlType='ControlType.MenuItem',editable=False,readable=False)]:
            with self.subTest(snapshot=snapshot):
                self.assertFalse(unverifiable(snapshot,'Weixin.exe',apps))

if __name__=='__main__':unittest.main()
