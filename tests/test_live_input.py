import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
ROOT=Path(__file__).resolve().parents[1]

def load():
    # 只测修订逻辑，不安装真实的键鼠监听
    saved={name:sys.modules.get(name) for name in ('pynput','pynput.keyboard','pynput.mouse')}
    package=types.ModuleType('pynput');package.keyboard=types.ModuleType('pynput.keyboard');package.mouse=types.ModuleType('pynput.mouse')
    sys.modules.update({'pynput':package,'pynput.keyboard':package.keyboard,'pynput.mouse':package.mouse})
    try:
        spec=importlib.util.spec_from_file_location('live_input_under_test',ROOT/'overlay/core/client/output/live_input.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    finally:
        for name,value in saved.items():
            if value is None:sys.modules.pop(name,None)
            else:sys.modules[name]=value
    return module

module=load()

class Foreground:
    def GetForegroundWindow(self):return 100

def session():
    live=module.LiveInput.__new__(module.LiveInput)
    live.lock=__import__('threading').RLock();live.user32=Foreground();live.available=True
    live.started_at=None;live.text='';live.blocked=False;live.finished=False;live.target=0
    live.begin(5.0)
    return live

class PreviewTests(unittest.TestCase):
    def run_update(self,live,text,outcomes,final=False):
        calls=[]
        async def replace(delete,suffix,paste=None):
            calls.append((delete,suffix));return outcomes.pop(0)
        result=asyncio.run(live.update(text,5.0,None,None,final=final,replace=replace))
        return result,calls

    def test_skipped_preview_leaves_the_final_result_due_in_full(self):
        # 微信这类程序不显示分段预览：预览被跳过后，最终结果仍要完整送出
        live=session()
        result,_=self.run_update(live,'你好',[None])
        self.assertFalse(result);self.assertFalse(live.blocked);self.assertEqual(live.text,'')
        result,calls=self.run_update(live,'你好世界',[True],final=True)
        self.assertTrue(result);self.assertEqual(calls,[(0,'你好世界')]);self.assertTrue(live.finished)

    def test_failed_preview_still_stops_later_input(self):
        live=session()
        result,_=self.run_update(live,'你好',[False])
        self.assertFalse(result);self.assertTrue(live.blocked)
        result,calls=self.run_update(live,'你好世界',[True],final=True)
        self.assertFalse(result);self.assertEqual(calls,[])

    def test_delivered_preview_is_revised_by_suffix_only(self):
        live=session()
        self.run_update(live,'你好',[True])
        result,calls=self.run_update(live,'你好世界',[True],final=True)
        self.assertTrue(result);self.assertEqual(calls,[(0,'世界')])

if __name__=='__main__':unittest.main()
