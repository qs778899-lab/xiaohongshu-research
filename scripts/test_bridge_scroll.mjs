import assert from 'node:assert/strict';
import {advanceDom,selectResults} from './xhs_bridge_driver.mjs';
globalThis.GUARD=()=>({});
globalThis.getComputedStyle=e=>({overflowY:e.overflow});
function el(h,ch,overflow,parent=null){return {scrollHeight:h,clientHeight:ch,overflow,parentElement:parent,scrollTop:0,querySelectorAll(){return []},getClientRects(){return ch>0?[{}]:[]},scrollBy({top}){this.scrollTop=Math.min(h-ch,this.scrollTop+top)},scrollTo({top}){this.scrollTop=Math.min(h-ch,top)}}}
const actual=el(699,281,'scroll');
const layout=el(627,209,'visible',actual);
const fake=el(425,0,'visible');
let roots=[fake,layout];
globalThis.document={querySelectorAll:s=>s==='.feeds-container,.search-result-container'?roots:[],scrollingElement:el(668,668,'visible')};
assert.equal(advanceDom({stage:'search'}).after,418);assert.equal(fake.scrollTop,0);assert.equal(layout.scrollTop,0);
assert.equal(advanceDom({stage:'search',resumeTop:100}).after,100);
const hidden=el(900,100,'hidden',actual);roots=[hidden];
assert.equal(advanceDom({stage:'search',resumeTop:120}).after,120);assert.equal(hidden.scrollTop,0);
const regular=el(1000,500,'auto');roots=[regular];
assert.equal(advanceDom({stage:'author'}).after,500);
roots=[fake];assert.equal(selectResults(),null);assert.equal(advanceDom({stage:'search'}).error,'CONTENT_LOADING');
roots=[];assert.equal(advanceDom({stage:'search'}).error,'CONTENT_LOADING');
roots=[regular];globalThis.GUARD=()=>({error:'ACCOUNT_MISMATCH'});const before=regular.scrollTop;
assert.equal(advanceDom({stage:'search'}).error,'ACCOUNT_MISMATCH');assert.equal(regular.scrollTop,before);
console.log('PASS visible result roots, loading guard, real scroll container, resume position and account guard');

// A routing link can exist without restoring a visible note in the scrollport.
function anchorFixture({card=true,noOp=false,hidden=false,documentScroll=false}={}) {
  let anchorCalls=0,numericCalls=0;
  const scroll=el(2400,500,'auto');scroll.clientWidth=700;
  scroll.getBoundingClientRect=()=>({top:0,left:0,right:700,bottom:500,width:700,height:500});
  const originalScrollTo=scroll.scrollTo;scroll.scrollTo=function(args){numericCalls++;originalScrollTo.call(this,args);};
  const scope=el(600,400,'visible',documentScroll?null:scroll);
  const target={isConnected:true,style:{display:hidden?'none':'block'},
    getClientRects(){return [{}];},
    getBoundingClientRect(){const top=1700-scroll.scrollTop;return {top,left:20,right:320,bottom:top+200,width:300,height:200};},
    scrollIntoView(){anchorCalls++;if(!noOp)scroll.scrollTop=1400;}};
  const link={href:'https://www.xiaohongshu.com/explore/'+'a'.repeat(24),
    closest:()=>card?target:null,getClientRects:()=>[],scrollIntoView(){throw new Error('EMPTY_LINK_SCROLLED');}};
  scope.querySelectorAll=selector=>selector==='a[href]'?[link]:[];roots=[scope];
  document.scrollingElement=documentScroll?scroll:el(500,500,'visible');
  globalThis.window={innerWidth:700,innerHeight:500};
  getComputedStyle=e=>({overflowY:e.overflow,display:e.style?.display || 'block',visibility:'visible',opacity:'1'});
  GUARD=()=>({});
  return {scroll,run(){return advanceDom({stage:'author',anchor:'a'.repeat(24),resumeTop:900});},
    calls:()=>({anchorCalls,numericCalls})};
}
let a=anchorFixture();let out=a.run();assert.equal(out.anchorRestored,true);assert.equal(out.after,1400);assert.deepEqual(a.calls(),{anchorCalls:1,numericCalls:0});
a=anchorFixture({card:false});out=a.run();assert.equal(out.anchorRestored,false);assert.equal(out.after,900);assert.deepEqual(a.calls(),{anchorCalls:0,numericCalls:1});
a=anchorFixture({noOp:true});out=a.run();assert.equal(out.anchorRestored,false);assert.equal(out.after,900);assert.deepEqual(a.calls(),{anchorCalls:1,numericCalls:1});
a=anchorFixture({hidden:true});out=a.run();assert.equal(out.anchorRestored,false);assert.equal(out.after,900);assert.deepEqual(a.calls(),{anchorCalls:0,numericCalls:1});
a=anchorFixture({documentScroll:true});out=a.run();assert.equal(out.anchorRestored,true);assert.equal(out.after,1400);
a=anchorFixture({noOp:true});let guardCalls=0;GUARD=()=>++guardCalls===1?{}:{error:'TARGET_MISMATCH'};
out=a.run();assert.equal(out.error,'TARGET_MISMATCH');assert.equal(a.scroll.scrollTop,0);assert.deepEqual(a.calls(),{anchorCalls:1,numericCalls:0});
console.log('PASS: six rendered-card anchor, empty-link, no-op, hidden, document-scroll and changed-target cases');
