"""Synthetic source-chain tests. No account, browser, or network is used."""
import base64
from contextlib import contextmanager
import copy
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
import unittest
from unittest.mock import patch

import test_bridge as fixture
import xhs_bridge as bridge
import xhs_loaded_image as images


class InspectedCommentSources(unittest.TestCase):
    def setUp(self):
        self.f=fixture.BridgeTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.project=self.f.project.path;self.cid='c'*24
        self.old='https://test.xhscdn.com/old.png';self.current='https://test.xhscdn.com/current.png'
        binding=copy.deepcopy(self.f.binding);binding.update(format=bridge.VERSION,project=str(self.project),runtime={},
            foreground_window_roles=[],background_text_collection=True,profile_guard_key='a'*64)
        binding['tabs']['detail'].update(owned=True,page='B'*32)
        bridge.save_binding(self.project,'test',binding)
        self.source=self.project/'comments.json';self.source.write_text(json.dumps(dict(
            uid=fixture.UID,url=fixture.URL,results=[dict(commentId=self.cid,text='Synthetic comment',images=[self.old])])))
        self.inv=self.project/'bridge'/'loaded-images'/('a'*32)/'inventory.json';self.inv.parent.mkdir(parents=True)
        self.inventory=dict(source=dict(file=str(self.source),sha256=self.sha(self.source)),kind='comment',
            commentId=self.cid,noteId=fixture.NOTE,uid=fixture.UID,url=fixture.URL,documentTimeOrigin=1000,
            inventoryOnly=True,readOnly=True,windowStateUnchanged=True,windowFocusedBefore=False,
            windowFocusedAfter=False,foregroundRequested=False,networkRequested=False,visualReviewPerformed=False,
            imageObservations=[dict(url=self.current,avatar=False,inlineEmoji=False,complete=True,width=1,height=1)])
        self.write_inventory();self.calls=[];self.after_call=None;test=self
        class Driver:
            def __init__(self,*args):pass
            def close(self):pass
            def call(self,action,binding,role,**fields):
                test.assertEqual((action,role),('read','detail'));test.calls.append(fields)
                if test.after_call:test.after_call()
                return dict(uid=fixture.UID,url=fixture.URL,noteId=fixture.NOTE,commentId=test.cid,kind='comment',
                    imageUrl=fields['imageUrl'],documentTimeOrigin=fields.get('documentTimeOrigin',1000),
                    width=1,height=1,windowStateUnchanged=True,readOnly=True,foregroundRequested=False,
                    networkRequested=False,visualReviewPerformed=False,
                    pngDataUrl='data:image/png;base64,'+base64.b64encode(b'\x89PNG\r\n\x1a\nsynthetic').decode())
        @contextmanager
        def lease(*args):yield ['synthetic-lock']
        self.driver=patch.object(images,'ImageDriver',Driver);self.driver.start();self.addCleanup(self.driver.stop)
        self.lease=patch.object(bridge,'lease',lease);self.lease.start();self.addCleanup(self.lease.stop)

    def sha(self,f):return hashlib.sha256(f.read_bytes()).hexdigest()
    def write_inventory(self):self.inv.write_text(json.dumps(self.inventory))
    def invoke(self,**kwargs):
        fields=dict(image_url=self.current,kind='comment',comment_id=self.cid,inventory_file=self.inv)
        return images.capture(self.project,'test',self.source,**{**fields,**kwargs})

    def test_current_observed_url_uses_the_original_comment_and_inventory_chain(self):
        r=self.invoke();self.assertEqual(r['inventory_source']['sha256'],self.sha(self.inv))
        self.assertEqual(r['source']['sha256'],self.sha(self.source));self.assertFalse(r['visualReviewPerformed'])
        self.assertEqual(self.calls[0]['documentTimeOrigin'],1000);self.assertEqual(self.calls[0]['inventoryUrl'],fixture.URL)

    def test_default_reader_still_requires_url_in_original_source(self):
        with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_OBSERVED_SOURCE_REQUIRED'):
            self.invoke(inventory_file=None)
        self.assertEqual(self.calls,[])
        r=self.invoke(inventory_file=None,image_url=self.old);self.assertNotIn('inventory_source',r)

    def test_only_canonical_archived_inventory_is_accepted(self):
        other=self.project/'copied-inventory.json';other.write_bytes(self.inv.read_bytes())
        with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_SOURCE_REQUIRED'):self.invoke(inventory_file=other)
        self.assertEqual(self.calls,[])

    def test_original_file_hash_must_still_match(self):
        self.source.write_text(self.source.read_text()+' ')
        with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_SOURCE_CHANGED'):self.invoke()
        self.assertEqual(self.calls,[])

    def test_identity_and_note_comment_scope_are_not_inherited(self):
        for key,value in [('uid','d'*24),('noteId','d'*24),('commentId','d'*24),('kind','body')]:
            with self.subTest(key=key):
                original=self.inventory[key];self.inventory[key]=value;self.write_inventory()
                with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_SCOPE_CHANGED'):self.invoke()
                self.inventory[key]=original
        self.assertEqual(self.calls,[])

    def test_unobserved_urls_avatars_and_emoji_cannot_be_read(self):
        with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_IMAGE_REQUIRED'):
            self.invoke(image_url='https://test.xhscdn.com/not-observed.png')
        for key in ['avatar','inlineEmoji']:
            self.inventory['imageObservations'][0][key]=True;self.write_inventory()
            with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_IMAGE_REQUIRED'):self.invoke()
            self.inventory['imageObservations'][0][key]=False
        self.assertEqual(self.calls,[])

    def test_inventory_needs_readonly_window_and_document_evidence(self):
        changes=[('readOnly',False),('windowStateUnchanged',False),('windowFocusedAfter',True),
                 ('foregroundRequested',True),('documentTimeOrigin',None),('documentTimeOrigin',float('inf'))]
        for key,value in changes:
            with self.subTest(key=key):
                original=self.inventory[key];self.inventory[key]=value;self.write_inventory()
                with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_STATE_REQUIRED'):self.invoke()
                self.inventory[key]=original
        self.assertEqual(self.calls,[])

    def test_original_source_and_inventory_are_rechecked_after_browser_read(self):
        for changed in ['source','inventory']:
            with self.subTest(changed=changed):
                self.write_inventory();before=self.source.read_bytes()
                self.after_call=lambda: (self.source if changed=='source' else self.inv).write_text('{}')
                with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_SOURCE_CHANGED'):self.invoke()
                self.source.write_bytes(before)

    def test_account_stop_and_foreground_binding_still_prevent_reading(self):
        with patch.object(bridge,'lease',side_effect=bridge.BridgeError('ACCESS_STOP')):
            with self.assertRaisesRegex(bridge.BridgeError,'ACCESS_STOP'):self.invoke()
        b=bridge.load_binding(self.project,'test');b['foreground_window_roles']=['detail'];bridge.save_binding(self.project,'test',b)
        with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_BACKGROUND_BINDING_REQUIRED'):self.invoke()
        self.assertEqual(self.calls,[])

    def test_inventory_is_only_for_comment_pixel_reads(self):
        for change in [dict(kind='body'),dict(inspect_only=True)]:
            with self.assertRaisesRegex(bridge.BridgeError,'LOADED_IMAGE_INVENTORY_ARGUMENTS_REQUIRED'):self.invoke(**change)
        self.assertEqual(self.calls,[])


class NativeImageWindowTests(unittest.TestCase):
    def run_js(self,body):
        node=shutil.which('node')
        if not node:self.skipTest('Node is not installed')
        module=Path(__file__).with_name('xhs_loaded_image_driver.mjs').as_uri()
        script='''import assert from 'node:assert/strict';
import {observeNativeImageWindow,verifyNativeImageWindow} from MODULE;
const url='https://www.xiaohongshu.com/explore/'+'a'.repeat(24);
const state={tabs:[{id:1,windowId:8,url,active:false},{id:2,windowId:8,url,active:true}],
  window:{id:8,focused:false,state:'normal'}};
const calls=[];
const native=async(method,args)=>{
  calls.push(method);
  if(method==='tabs.query')return structuredClone(state.tabs.filter(t=>t.url===args[0].url));
  if(method==='tabs.get')return structuredClone(state.tabs.find(t=>t.id===args[0]));
  if(method==='windows.get')return structuredClone(state.window);
  throw Error('Unexpected native mutation');
};
'''.replace('MODULE',json.dumps(module))+body
        result=subprocess.run([node,'--input-type=module','-'],input=script,text=True,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_duplicate_urls_in_one_window_are_audited_without_selecting_a_tab(self):
        self.run_js('''const before=await observeNativeImageWindow(native,url);
assert.deepEqual(before.tabs.map(t=>t.id),[1,2]);
const proof=await verifyNativeImageWindow(native,url,before);
assert.equal(proof.nativeUrlMatchCount,2);assert.equal(proof.windowStateUnchanged,true);
assert.equal(proof.windowFocusedBefore,false);assert.equal(proof.windowFocusedAfter,false);
assert(calls.every(x=>['tabs.query','tabs.get','windows.get'].includes(x)));''')

    def test_single_tab_and_reordered_duplicate_matches_remain_valid(self):
        self.run_js('''const before=await observeNativeImageWindow(native,url);state.tabs.reverse();
assert.equal((await verifyNativeImageWindow(native,url,before)).nativeUrlMatchCount,2);
state.tabs.pop();const single=await observeNativeImageWindow(native,url);
assert.equal((await verifyNativeImageWindow(native,url,single)).nativeUrlMatchCount,1);''')

    def test_missing_cross_window_or_malformed_native_matches_are_rejected(self):
        self.run_js('''const original=structuredClone(state.tabs);
for(const change of [()=>state.tabs=[],()=>state.tabs[1].windowId=9,
  ()=>state.tabs[1].id=1,()=>state.tabs[0].active=null,()=>state.tabs[0].id=-1,
  ()=>state.window.id=9,()=>state.window.focused=null]) {
  state.tabs=structuredClone(original);state.window={id:8,focused:false,state:'normal'};change();
  await assert.rejects(()=>observeNativeImageWindow(native,url),/LOADED_IMAGE_NATIVE_TARGET_UNCONFIRMED/);
}''')

    def test_any_matching_tab_or_window_change_discards_the_read(self):
        self.run_js('''const original=structuredClone(state.tabs);
for(const change of [()=>state.tabs.pop(),()=>state.tabs[0].active=true,
  ()=>state.tabs[1].url+='?changed=1',()=>state.tabs[1].windowId=9,
  ()=>state.tabs[1]=structuredClone(state.tabs[0]),
  ()=>state.tabs.push({id:3,windowId:8,url,active:false}),
  ()=>state.window.focused=true,()=>state.window.state='minimized']) {
  state.tabs=structuredClone(original);state.window={id:8,focused:false,state:'normal'};
  const before=await observeNativeImageWindow(native,url);change();
  await assert.rejects(()=>verifyNativeImageWindow(native,url,before),/LOADED_IMAGE_WINDOW_CHANGED/);
}''')

    def test_native_tab_race_after_url_inventory_is_rejected(self):
        self.run_js('''const before=await observeNativeImageWindow(native,url);
const raced=async(method,args)=>method==='tabs.get'?{...await native(method,args),active:true}:native(method,args);
await assert.rejects(()=>verifyNativeImageWindow(raced,url,before),/LOADED_IMAGE_WINDOW_CHANGED/);''')

    def test_duplicate_inventory_cannot_hide_a_missing_candidate(self):
        self.run_js('''const before=await observeNativeImageWindow(native,url);
const raced=async(method,args)=>method==='tabs.query'?[structuredClone(state.tabs[0]),structuredClone(state.tabs[0])]:native(method,args);
await assert.rejects(()=>verifyNativeImageWindow(raced,url,before),/LOADED_IMAGE_WINDOW_CHANGED/);''')


if __name__=='__main__':unittest.main()
