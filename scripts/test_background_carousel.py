"""Offline source/target/focus invariants; accounts and pixels are synthetic."""
from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_bridge as fixture
import xhs_background_carousel as carousel
import xhs_bridge as bridge


class BackgroundCarousel(unittest.TestCase):
    def setUp(self):
        self.f=fixture.BridgeTests();self.f.setUp();self.project=self.f.project.path
        self.binding=dict(self.f.binding,format=bridge.VERSION,project=str(self.project),runtime={},foreground_window_roles=[],
            background_text_collection=True,profile_guard_key='a'*64)
        self.binding['tabs']['detail'].update(page='B'*32,session='xhs-test-detail',last_url=fixture.URL)
        bridge.save_binding(self.project,'test',self.binding)
        self.urls=['https://example.invalid/image-'+str(i)+'.png' for i in range(3)]
        self.source=self.project/'body-source.json'
        self.source.write_text(json.dumps(dict(url=fixture.URL,uid=fixture.UID,body='Synthetic body',
            media=[{'tag':'IMG','url':u} for u in self.urls])))
        self.copy_calls=[];self.after_copy=None;test=self
        class Driver:
            def __init__(self):
                self.calls=[];self.index=0;self.origin=1000;self.focus=False;self.ready=True
                self.url=fixture.URL;self.uid=fixture.UID;self.unknown_at=None;self.video=False
                self.bad_url=False;self.ambiguous=False;self.loading=None;self.extra_images=[];self.zero_decode=False
            def call(self,action,binding,role,**fields):
                test.assertEqual(binding['context_id'],test.binding['context_id']);test.assertEqual(role,'detail')
                self.calls.append((action,copy.deepcopy(fields)));page=binding['tabs'][role]['page']
                if action=='metadata':return dict(page=page,url=self.url)
                if action=='identity':return dict(page=page,url=self.url,uid=self.uid,visible=False)
                if action=='reading_state':return dict(page=page,url=self.url,uid=self.uid,documentTimeOrigin=self.origin)
                if action=='registered_window_state':
                    if self.ambiguous:raise bridge.BridgeError('REGISTERED_WINDOW_UNIQUE_MATCH_REQUIRED')
                    return dict(page=page,url=self.url,uid=self.uid,readOnly=True,targetVerified=True,
                        scope='unique_registered_page_window_only',windowFocusRequested=False,windowRestoreRequested=False,
                        window=dict(id=7,state='normal',focused=self.focus),tab=dict(id=4,windowId=7,url=self.url,active=True))
                if action=='media_state':
                    return dict(index=self.index,count=3,kind='video' if self.video else 'empty_or_unloaded' if self.zero_decode and not self.ready else 'image',mediaEvidence=dict(
                        images=[dict(src='https://example.invalid/unobserved.png' if self.bad_url else test.urls[self.index],
                            loaded=self.ready,complete=self.ready,naturalWidth=0 if self.zero_decode and not self.ready else 1,
                            naturalHeight=0 if self.zero_decode and not self.ready else 1,loading=self.loading,
                            visible=True,rect=dict(width=10,height=10))]+copy.deepcopy(self.extra_images),
                        videos=[{}] if self.video else [],backgrounds=[]))
                if action=='media_select':
                    test.assertTrue(fields['backgroundText']);test.assertEqual(fields['expectedIndex'],self.index)
                    test.assertEqual(fields['expectedCount'],3)
                    if fields['index']==self.unknown_at:raise bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN')
                    self.index=fields['index'];return dict(selectionSubmitted=True)
                raise AssertionError('Forbidden browser action: '+action)
        self.driver=Driver()
        @contextmanager
        def lease(*args):yield ['synthetic-account-lock']
        self.lease=patch.object(bridge,'lease',lease);self.lease.start()
        self.sleep=patch.object(carousel.time,'sleep');self.sleep.start()

    def tearDown(self):self.sleep.stop();self.lease.stop();self.f.tearDown()

    def copier(self,project,name,source,url):
        self.copy_calls.append(url);png=project/('pixel-'+str(len(self.copy_calls))+'.png')
        png.write_bytes(b'\x89PNG\r\n\x1a\nsynthetic-pixel')
        result=dict(noteId=fixture.NOTE,uid=fixture.UID,kind='body',imageUrl=url,width=1,height=1,
            documentTimeOrigin=self.driver.origin,windowStateUnchanged=True,foregroundRequested=False,networkRequested=False,
            source=dict(file=str(source),sha256=carousel.sha(source)),png_file=str(png),png_sha256=carousel.sha(png))
        if self.after_copy:self.after_copy(result)
        return result

    def invoke(self,positions=(2,),source=None,loading_driver=None):
        return carousel.capture(self.project,'test',source or self.source,positions,driver=self.driver,copier=self.copier,loading_driver=loading_driver)

    def selections(self):return [v for action,v in self.driver.calls if action=='media_select']

    def test_reads_requested_original_positions_without_foreground_or_screenshot(self):
        result=self.invoke([2,3])
        self.assertEqual([c['position'] for c in result['captures']],[2,3])
        self.assertTrue(result['requested_positions_captured']);self.assertFalse(result['complete'])
        self.assertFalse(result['reviewed']);self.assertFalse(result['whole_post_media_complete'])
        self.assertEqual(len(self.selections()),2);self.assertEqual(self.copy_calls,self.urls[1:])
        self.assertFalse(self.driver.focus)
        self.assertTrue(all(c['actual_visual_review_performed'] is False for c in result['captures']))
        self.assertFalse(any(a in {'activate','navigate','reload','screenshot'} for a,_ in self.driver.calls))

    def test_current_position_needs_no_carousel_action(self):
        result=self.invoke([1]);self.assertTrue(result['requested_positions_captured']);self.assertEqual(self.selections(),[])

    def test_decoded_zero_size_duplicate_does_not_change_selected_resource(self):
        self.driver.extra_images=[dict(src=self.urls[0],visible=False,complete=True,
            naturalWidth=1,naturalHeight=1,rect=dict(width=0,height=0))]
        result=self.invoke([1]);self.assertTrue(result['requested_positions_captured'])
        self.assertEqual(self.copy_calls,[self.urls[0]]);self.assertEqual(self.selections(),[])

    def test_second_resource_or_rendered_or_unconfirmed_image_stays_ambiguous(self):
        base=dict(src=self.urls[0],visible=False,complete=True,naturalWidth=1,naturalHeight=1,
                  rect=dict(width=0,height=0))
        for change in [dict(src=self.urls[1]),dict(visible=True,rect=dict(width=10,height=10)),
                       dict(naturalWidth=2),dict(rect={}),dict(complete=False)]:
            with self.subTest(change=change):
                self.driver.extra_images=[{**base,**change}];result=self.invoke([1])
                self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_SINGLE_IMAGE_REQUIRED')
        self.assertEqual(self.copy_calls,[]);self.assertEqual(self.selections(),[])

    def test_unknown_selection_is_not_replayed_with_another_request_shape(self):
        self.driver.unknown_at=1
        first=self.invoke([2,3]);self.assertEqual(first['position_gaps'][0]['code'],'COMMAND_OUTCOME_UNKNOWN')
        other=self.project/'other-body.json';other.write_bytes(self.source.read_bytes())
        second=self.invoke([2],source=other)
        self.assertEqual(second['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_SELECTION_ALREADY_ATTEMPTED')
        self.assertEqual(len(self.selections()),1);self.assertEqual(self.copy_calls,[])

    def test_late_decoding_can_be_read_without_replaying_the_selection(self):
        self.driver.ready=False
        first=self.invoke();self.assertEqual(first['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_IMAGE_NOT_DECODED')
        self.assertEqual(self.driver.index,1);self.assertEqual(len(self.selections()),1)
        self.driver.ready=True;second=self.invoke()
        self.assertTrue(second['requested_positions_captured']);self.assertEqual(len(self.selections()),1)

    def loading_driver(self,decode=True):
        test=self
        class Loading:
            def __init__(self):self.calls=[]
            def call(self,action,binding,role,**fields):
                self.calls.append(action);test.assertEqual(role,'detail')
                test.driver.loading='eager' if action=='prepare' else 'lazy'
                if action=='prepare':test.driver.ready=decode
                return {**fields,'uid':fixture.UID,'windowStateUnchanged':True,'foregroundRequested':False,
                    'prepared':action=='prepare','restored':action=='restore'}
        return Loading()

    def test_lazy_original_image_is_prepared_once_and_its_attribute_restored(self):
        self.driver.ready=False;self.driver.loading='lazy';loader=self.loading_driver()
        result=self.invoke(loading_driver=loader)
        self.assertTrue(result['requested_positions_captured']);self.assertEqual(loader.calls,['prepare','restore'])
        self.assertEqual(self.driver.loading,'lazy');self.assertEqual(len(self.selections()),1)

    def test_lazy_main_with_predecoded_zero_size_copy_is_loaded_once(self):
        self.driver.ready=False;self.driver.zero_decode=True;self.driver.loading='lazy'
        self.driver.extra_images=[dict(src=self.urls[1],visible=False,complete=True,
            naturalWidth=1,naturalHeight=1,rect=dict(width=0,height=0))]
        loader=self.loading_driver();result=self.invoke(loading_driver=loader)
        self.assertTrue(result['requested_positions_captured'])
        self.assertEqual(loader.calls,['prepare','restore']);self.assertEqual(self.copy_calls,[self.urls[1]])
        self.assertEqual(self.driver.loading,'lazy');self.assertEqual(len(self.selections()),1)

    def test_other_zero_size_resource_does_not_trigger_loading(self):
        self.driver.ready=False;self.driver.zero_decode=True;self.driver.loading='lazy'
        self.driver.extra_images=[dict(src=self.urls[2],visible=False,complete=True,
            naturalWidth=1,naturalHeight=1,rect=dict(width=0,height=0))]
        loader=self.loading_driver();result=self.invoke(loading_driver=loader)
        self.assertFalse(result['requested_positions_captured']);self.assertEqual(loader.calls,[])
        self.assertEqual(self.copy_calls,[]);self.assertEqual(self.driver.loading,'lazy')

    def test_video_with_lazy_image_does_not_trigger_loading(self):
        self.driver.video=True;self.driver.ready=False;self.driver.loading='lazy'
        loader=self.loading_driver();result=self.invoke(loading_driver=loader)
        self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_IMAGE_ONLY')
        self.assertEqual(loader.calls,[]);self.assertEqual(self.copy_calls,[])

    def test_unsuccessful_lazy_loading_restores_attribute_without_new_preparation(self):
        self.driver.ready=False;self.driver.loading='lazy';loader=self.loading_driver(decode=False)
        first=self.invoke(loading_driver=loader)
        self.assertEqual(first['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_IMAGE_NOT_DECODED')
        self.assertEqual(self.driver.loading,'lazy');self.assertEqual(loader.calls,['prepare','restore'])
        second=self.invoke(loading_driver=loader)
        self.assertEqual(second['position_gaps'][0]['code'],'BACKGROUND_IMAGE_LOADING_ALREADY_ATTEMPTED')
        self.assertEqual(loader.calls,['prepare','restore']);self.assertEqual(len(self.selections()),1)

    def test_video_is_not_treated_as_a_static_image(self):
        self.driver.video=True;result=self.invoke()
        self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_IMAGE_ONLY');self.assertEqual(self.copy_calls,[])

    def test_unobserved_asset_is_never_copied(self):
        self.driver.bad_url=True;result=self.invoke()
        self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_OBSERVED_IMAGE_REQUIRED');self.assertEqual(self.copy_calls,[])

    def test_exact_target_change_stops_before_media_action(self):
        self.driver.url=fixture.URL.replace(fixture.NOTE,'9'*24);result=self.invoke()
        self.assertEqual(result['position_gaps'][0]['code'],'UNEXPECTED_TARGET_CHANGE')
        self.assertEqual(self.selections(),[]);self.assertEqual(self.copy_calls,[])

    def test_wrong_logged_in_account_stops_before_media_action(self):
        self.driver.uid='9'*24;result=self.invoke()
        self.assertEqual(result['position_gaps'][0]['code'],'ACCOUNT_MISMATCH');self.assertEqual(self.selections(),[])

    def test_ambiguous_native_window_has_no_foreground_fallback(self):
        self.driver.ambiguous=True;result=self.invoke()
        self.assertEqual(result['position_gaps'][0]['code'],'REGISTERED_WINDOW_UNIQUE_MATCH_REQUIRED')
        self.assertEqual(self.selections(),[]);self.assertEqual(self.copy_calls,[])

    def test_post_copy_document_position_or_focus_changes_reject_pixels(self):
        for kind,expected in [('origin','BACKGROUND_CAROUSEL_DOCUMENT_CHANGED'),
                              ('position','BACKGROUND_CAROUSEL_IMAGE_CHANGED'),
                              ('focus','BACKGROUND_CAROUSEL_WINDOW_CHANGED')]:
            with self.subTest(kind=kind):
                self.driver.index=0;self.driver.origin+=1000;self.driver.focus=False
                def change(result):
                    if kind=='origin':self.driver.origin+=1
                    elif kind=='position':self.driver.index=2
                    else:self.driver.focus=True
                self.after_copy=change;result=self.invoke()
                self.assertEqual(result['captures'],[]);self.assertEqual(result['position_gaps'][0]['code'],expected)
        self.assertFalse(any(a in {'activate','navigate','reload','screenshot'} for a,_ in self.driver.calls))

    def test_changed_body_source_is_not_accepted_after_pixel_copy(self):
        self.after_copy=lambda result:self.source.write_text('{}')
        result=self.invoke();self.assertEqual(result['captures'],[])
        self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_SOURCE_CHANGED')

    def test_pixel_hash_or_scope_mismatch_is_rejected(self):
        self.after_copy=lambda result:result.update(png_sha256='0'*64)
        result=self.invoke();self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_PIXEL_SOURCE_CHANGED')

    def test_copier_identity_asset_and_document_must_match_the_selected_image(self):
        for field,value in [('uid','9'*24),('imageUrl',self.urls[0]),('documentTimeOrigin',999),('kind','comment')]:
            with self.subTest(field=field):
                self.driver.origin+=1000
                self.after_copy=lambda result:result.update({field:value})
                result=self.invoke();self.assertEqual(result['captures'],[])
                self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_PIXEL_SCOPE_CHANGED')

    def test_binding_cannot_expand_to_foreground_between_steps(self):
        def change(result):
            b=copy.deepcopy(self.binding);b['foreground_window_roles']=['detail'];bridge.save_binding(self.project,'test',b)
        self.after_copy=change;result=self.invoke();self.assertEqual(result['captures'],[])
        self.assertEqual(result['position_gaps'][0]['code'],'BACKGROUND_CAROUSEL_OWNED_BACKGROUND_REQUIRED')
        self.assertEqual(bridge.load_binding(self.project,'test')['foreground_window_roles'],['detail'])

    def test_invalid_positions_are_rejected_without_any_browser_call(self):
        for values in [[],[1,1],[True],[0],[-1]]:
            with self.assertRaises(bridge.BridgeError):self.invoke(values)
        self.assertEqual(self.driver.calls,[])

    def test_source_from_another_account_is_rejected_before_browser_read(self):
        data=json.loads(self.source.read_text());data['uid']='9'*24;self.source.write_text(json.dumps(data))
        with self.assertRaisesRegex(bridge.BridgeError,'BACKGROUND_CAROUSEL_SOURCE_ACCOUNT_REQUIRED'):self.invoke()
        self.assertEqual(self.driver.calls,[])

    def test_partial_batch_preserves_captured_pixels_and_never_claims_completion(self):
        self.driver.unknown_at=2;result=self.invoke([2,3])
        self.assertEqual([c['position'] for c in result['captures']],[2]);self.assertEqual(result['uncompleted_positions'],[3])
        self.assertFalse(result['requested_positions_captured']);self.assertFalse(result['whole_post_media_complete'])

    def test_account_lease_remains_mandatory(self):
        with patch.object(bridge,'lease',side_effect=bridge.BridgeError('ACCESS_STOP')):
            with self.assertRaisesRegex(bridge.BridgeError,'ACCESS_STOP'):self.invoke()
        self.assertEqual(self.driver.calls,[]);self.assertEqual(self.copy_calls,[])


if __name__=='__main__':unittest.main()
