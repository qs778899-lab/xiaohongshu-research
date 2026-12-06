"""Real HTML lazy-loading semantics in isolated, intercepted synthetic pages."""
import unittest

import test_loaded_image_dom as loaded_fixture


class BackgroundImageLoadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):loaded_fixture.LoadedImageTests.setUpClass()

    @classmethod
    def tearDownClass(cls):loaded_fixture.LoadedImageTests.tearDownClass()

    def setUp(self):
        self.f=loaded_fixture.LoadedImageTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.page=self.f.page;self.url='https://test.xhscdn.com/late/pixel.png'
        self.page.evaluate('url=>{document.querySelector(".note-detail-mask").innerHTML=`<div class="note-slider" style="position:absolute;top:20000px;width:100px;height:100px"><div class="swiper-slide" data-swiper-slide-index="0"></div><div class="swiper-slide swiper-slide-active" data-swiper-slide-index="1"><img loading="lazy" crossorigin="anonymous" src="${url}"></div></div>`}',self.url)
        self.opts=dict(noteId='a'*24,kind='body',imageUrl=self.url,index=1,count=2,
            documentTimeOrigin=self.page.evaluate('performance.timeOrigin'),token='e'*32)

    def run_loading(self,action='prepare',guard_error=None,**changes):
        guard='()=>({error:"'+guard_error+'"})' if guard_error else '()=>({uid:"'+ 'b'*24 +'",url:location.href})'
        code='o=>{const GUARD='+guard+';'+self.f.script+';return backgroundImageLoadingDom(o)}'
        return self.page.evaluate(code,{**self.opts,'action':action,**changes})

    def test_original_lazy_image_loads_normally_and_restores_without_source_or_other_tab_change(self):
        before=self.page.evaluate('document.querySelector("img").getAttribute("src")')
        self.assertFalse(self.page.evaluate('document.querySelector("img").complete'))
        self.assertNotIn(self.url,self.f.requests)
        r=self.run_loading();self.assertTrue(r['prepared']);self.assertFalse(r['directNetworkRequested'])
        self.page.wait_for_function('document.querySelector("img").naturalWidth>0')
        self.assertIn(self.url,self.f.requests)
        self.assertEqual(self.page.evaluate('document.querySelector("img").getAttribute("src")'),before)
        self.assertTrue(self.run_loading('restore')['restored'])
        self.assertEqual(self.page.evaluate('document.querySelector("img").getAttribute("loading")'),'lazy')
        n=len(self.f.requests);pixels=self.f.run_image(imageUrl=self.url)
        self.assertEqual(pixels['width'],1);self.assertEqual(len(self.f.requests),n)
        self.assertEqual(self.f.other.evaluate('[state,document.querySelector("input").value]'),[42,'kept'])

    def test_wrong_document_position_count_and_asset_do_not_change_the_attribute(self):
        for values in [dict(documentTimeOrigin=1),dict(index=0),dict(count=3),
                       dict(imageUrl='https://test.xhscdn.com/absent.png')]:
            self.assertIn('error',self.run_loading(**values))
            self.assertEqual(self.page.evaluate('document.querySelector("img").getAttribute("loading")'),'lazy')
        self.assertNotIn(self.url,self.f.requests)

    def test_restore_requires_its_own_nonce(self):
        self.assertTrue(self.run_loading()['prepared'])
        wrong=self.run_loading('restore',token='f'*32)
        self.assertEqual(wrong['error'],'BACKGROUND_IMAGE_RESTORE_SCOPE_CHANGED')
        self.assertEqual(self.page.evaluate('document.querySelector("img").getAttribute("loading")'),'eager')
        self.assertTrue(self.run_loading('restore')['restored'])

    def test_changed_resource_is_not_overwritten_during_restore(self):
        self.run_loading();self.page.evaluate('document.querySelector("img").src="https://test.xhscdn.com/other/pixel.png"')
        self.assertEqual(self.run_loading('restore')['error'],'BACKGROUND_IMAGE_RESOURCE_CHANGED')
        self.assertTrue(self.page.evaluate('document.querySelector("img").src.endsWith("/other/pixel.png")'))
        self.assertEqual(self.page.evaluate('document.querySelector("img").getAttribute("loading")'),'eager')

    def test_existing_account_guard_still_stops_preparation(self):
        self.assertEqual(self.run_loading(guard_error='ACCOUNT_MISMATCH'),{'error':'ACCOUNT_MISMATCH'})
        self.assertEqual(self.page.evaluate('document.querySelector("img").getAttribute("loading")'),'lazy')

    def add_loaded_copy(self,visible=False,foreign=False):
        self.page.evaluate('o=>{const original=document.querySelector("img");const copy=original.cloneNode();copy.loading="eager";copy.id="copy";if(o.foreign)copy.src="https://test.xhscdn.com/other/pixel.png";if(!o.visible)copy.style="width:0;height:0";original.before(copy)}',dict(visible=visible,foreign=foreign))
        self.page.wait_for_function('document.querySelector("#copy").naturalWidth>0')

    def test_restore_original_attribute_after_platform_adds_zero_size_copy(self):
        self.run_loading();self.page.wait_for_function('document.querySelector("img").naturalWidth>0')
        self.add_loaded_copy();self.assertTrue(self.run_loading('restore')['restored'])
        self.assertEqual(self.page.evaluate('[...document.querySelectorAll("img")].map(e=>e.getAttribute("loading"))'),['eager','lazy'])
        self.assertEqual(self.f.other.evaluate('[state,document.querySelector("input").value]'),[42,'kept'])

    def add_precached_copy(self,changed_query=False):
        self.page.evaluate('o=>{const original=document.querySelector("img");original.id="primary";original.style="width:100px;height:100px";const copy=original.cloneNode();copy.id="copy";copy.src=o.url+(o.changedQuery?"?other=/pixel.png":"");copy.loading="eager";copy.style="width:0;height:0";original.before(copy)}',dict(url=self.url,changedQuery=changed_query))
        self.page.wait_for_function('document.querySelector("#copy").naturalWidth>0')

    def test_predecoded_zero_size_copy_does_not_block_undecoded_original(self):
        self.add_precached_copy()
        # Pin the observed decode lag; the intercepted browser may otherwise
        # share its cache with the main element before this assertion runs.
        self.page.evaluate('()=>{const e=document.querySelector("#primary");for(const [k,v] of Object.entries({complete:false,naturalWidth:0,naturalHeight:0}))Object.defineProperty(e,k,{configurable:true,value:v})}')
        self.assertEqual(self.page.evaluate('document.querySelector("#primary").naturalWidth'),0)
        self.assertTrue(self.run_loading()['prepared'])
        self.page.evaluate('()=>{const e=document.querySelector("#primary");for(const k of ["complete","naturalWidth","naturalHeight"])delete e[k]}')
        self.page.wait_for_function('document.querySelector("#primary").naturalWidth>0')
        self.assertTrue(self.run_loading('restore')['restored'])
        self.assertEqual(self.page.evaluate('["primary","copy"].map(id=>document.getElementById(id).getAttribute("loading"))'),['lazy','eager'])
        self.assertEqual(self.page.evaluate('document.querySelector("#primary").src'),self.url)
        self.assertEqual(self.f.other.evaluate('[state,document.querySelector("input").value]'),[42,'kept'])

    def test_predecoded_copy_with_changed_query_cannot_authorize_lazy_loading(self):
        self.add_precached_copy(changed_query=True)
        self.assertEqual(self.run_loading()['error'],'BACKGROUND_IMAGE_RESOURCE_CHANGED')
        self.assertEqual(self.page.evaluate('document.querySelector("#primary").getAttribute("loading")'),'lazy')

    def test_second_rendered_image_is_not_accepted_for_restore(self):
        self.run_loading();self.page.wait_for_function('document.querySelector("img").naturalWidth>0');self.add_loaded_copy(visible=True)
        self.assertEqual(self.run_loading('restore')['error'],'BACKGROUND_IMAGE_RESOURCE_CHANGED')
        self.assertEqual(self.page.evaluate('[...document.querySelectorAll("img")].map(e=>e.getAttribute("loading"))'),['eager','eager'])

    def test_zero_size_other_resource_is_not_accepted_for_restore(self):
        self.run_loading();self.page.wait_for_function('document.querySelector("img").naturalWidth>0');self.add_loaded_copy(foreign=True)
        self.assertEqual(self.run_loading('restore')['error'],'BACKGROUND_IMAGE_RESOURCE_CHANGED')

    def test_replacement_element_cannot_use_original_restore_nonce(self):
        self.run_loading();self.page.wait_for_function('document.querySelector("img").naturalWidth>0')
        self.page.evaluate('()=>{const e=document.querySelector("img");e.replaceWith(e.cloneNode())}')
        self.page.wait_for_function('document.querySelector("img").naturalWidth>0')
        self.assertEqual(self.run_loading('restore')['error'],'BACKGROUND_IMAGE_RESTORE_SCOPE_CHANGED')

    def test_already_decoded_current_image_needs_no_loading_mutation(self):
        self.run_loading();self.page.wait_for_function('document.querySelector("img").naturalWidth>0');self.run_loading('restore')
        n=len(self.f.requests);r=self.run_loading(token='f'*32)
        self.assertFalse(r['prepared']);self.assertTrue(r['alreadyDecoded']);self.assertFalse(r['changed'])
        self.assertEqual(len(self.f.requests),n)
        self.assertEqual(self.page.evaluate('document.querySelector("img").getAttribute("loading")'),'lazy')


if __name__=='__main__':unittest.main()
