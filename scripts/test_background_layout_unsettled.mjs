// Masonry readiness from real note-wrapper geometry, not titles or viewport intersection.
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {inspectDom,selectResults} from './xhs_bridge_driver.mjs';

const uid='1'.repeat(24),author='4'.repeat(24),query='Synthetic query';let checks=0;
function read(spec={}) {
  const stage=spec.stage??'search';
  const authorPath='/user/profile/'+author;
  const route=spec.route??(stage==='author'?'user/profile/'+author:'search_result');
  const element=(rect={},style={})=>({rect:{x:0,y:0,width:1000,height:600,...rect},
    style:{display:'block',visibility:'visible',opacity:'1',position:'relative',transform:'none',overflowY:'visible',...style},
    clientWidth:1000,clientHeight:600,scrollHeight:1800,scrollTop:0,isConnected:true,parentElement:null,
    innerText:'',getClientRects(){return [this.rect];},getBoundingClientRect(){return this.rect;},
    querySelector(){return null;},querySelectorAll(){return [];},closest(){return null;}});
  const scroller=element({}, {overflowY:'auto'});
  const scope=element({height:spec.zeroWrapper?0:1500});scope.parentElement=scroller;
  if(spec.zeroWrapper)scope.clientHeight=0;
  const positions=spec.positions??[[188,-227],[188,-227],[188,-227]];
  const wrappers=positions.map(([x,y],index)=>{
    const card=element({x,y,width:249,height:270+index*40},
      {position:spec.position??'absolute',transform:spec.transform??'none'});
    card.parentElement=scope;return card;
  });
  const links=wrappers.map((card,index)=>({innerText:'Synthetic card '+index,
    href:'https://www.xiaohongshu.com/'+route+'/'+String(spec.sameId?10:10+index).padStart(24,'0'),
    getClientRects:()=>[{}],closest:()=>spec.sameWrapper?wrappers[0]:card}));
  scope.querySelectorAll=selector=>selector==='a[href]'?links:[];
  scope.contains=card=>wrappers.includes(card);
  const me={innerText:'我',href:'https://www.xiaohongshu.com/user/profile/'+uid};
  const document={hidden:true,scrollingElement:scroller,querySelector:()=>null,
    querySelectorAll(selector){
      if(selector==='a[href*="/user/profile/"]')return [me];
      if(selector==='.feeds-container,.search-result-container')return [scope];
      return [];
    }};
  const context={URL,document,location:{href:'https://www.xiaohongshu.com'+(stage==='author'?authorPath:'/search_result/?keyword='+encodeURIComponent(query))},
    window:{innerWidth:1280,innerHeight:666,...(spec.initialState?{__INITIAL_STATE__:spec.initialState}:{})},getComputedStyle:node=>node.style};
  vm.createContext(context);vm.runInContext('const selectResults='+selectResults.toString()+';globalThis.inspect='+inspectDom.toString(),context);
  return context.inspect({uid:spec.expectedUid??uid,stage,query:stage==='author'?undefined:query,
    expectedPath:spec.expectedPath??(stage==='author'?authorPath:'/search_result/'),backgroundText:spec.backgroundText??true,
    allowUnsettledPage1:spec.allowUnsettledPage1??false,
    guardOnly:spec.guardOnly??false});
}
for(const spec of [{},{zeroWrapper:true},{positions:[[0,0],[2,3],[4,5]]}]) {
  assert.equal(read(spec).error,'BACKGROUND_LAYOUT_UNSETTLED');checks++;
}
for(const spec of [
  {positions:[[0,0],[260,0],[520,0]]}, // Same row is normal: the x coordinates differ.
  {positions:[[0,0],[260,0],[0,400],[260,400]]},
  {zeroWrapper:true,positions:[[0,-1800],[260,-1800],[0,-1400]]},
  {positions:[[188,-227],[188,-227]]}, // Two cards do not establish a collapsed layout.
  {sameId:true},{sameWrapper:true},{position:'static'},
  {transform:'matrix(1, 0, 0, 1, 0, 0)'}, // Exact observed none is required.
  {backgroundText:false},{backgroundText:'true'},
]) {
  const result=read(spec);assert.equal(result.error,undefined,JSON.stringify(spec));
  assert.equal(result.visible,false);checks++;
}
assert.equal(read({guardOnly:true}).error,'BACKGROUND_LAYOUT_UNSETTLED');checks++;
// Author history uses the same masonry, with author-qualified note links.
for(const spec of [{},{zeroWrapper:true},{route:'explore'},{route:'search_result'},{guardOnly:true}]) {
  assert.equal(read({stage:'author',...spec}).error,'BACKGROUND_LAYOUT_UNSETTLED');checks++;
}
for(const spec of [
  {positions:[[0,0],[260,0],[520,0]]},
  {positions:[[0,-1800],[260,-1800],[0,-1400]]},
  {sameId:true},{backgroundText:false},{backgroundText:'true'},
]) {
  assert.equal(read({stage:'author',...spec}).error,undefined);checks++;
}
assert.equal(read({stage:'author',expectedUid:'9'.repeat(24)}).error,'ACCOUNT_MISMATCH');checks++;
assert.equal(read({stage:'author',expectedPath:'/user/profile/'+'8'.repeat(24)}).error,'TARGET_MISMATCH');checks++;
// Opt-in page-1 fallback extracts DOM cards on search backgroundText while flagging layoutUnsettledPage1Only.
const page1=read({allowUnsettledPage1:true});
assert.equal(page1.error,undefined);
assert.equal(page1.layoutUnsettledPage1Only,true);
assert.equal(page1.cards.length,3);checks++;
// Opt-in page-1 fallback must still reject guardOnly and author listing scopes.
assert.equal(read({allowUnsettledPage1:true,guardOnly:true}).error,'BACKGROUND_LAYOUT_UNSETTLED');checks++;
assert.equal(read({stage:'author',allowUnsettledPage1:true}).error,'BACKGROUND_LAYOUT_UNSETTLED');checks++;
// Hydrated search.feeds items with real xsecToken merge cleanly without duplicating DOM notes or non-notes.
const hydrated=read({allowUnsettledPage1:true,initialState:{search:{feeds:{_rawValue:[
  {modelType:'hot_query',id:'9'.repeat(24),xsecToken:'ignored'},
  {modelType:'note',id:String(10).padStart(24,'0'),xsecToken:'dup',noteCard:{displayTitle:'Dup DOM'}},
  {modelType:'note',id:'a'.repeat(24),xsecToken:'',noteCard:{displayTitle:'Missing token'}},
  {modelType:'note',id:'b'.repeat(24),xsecToken:'realTok123',noteCard:{displayTitle:'Page2 note',user:{nickname:'StudentA',userId:'c'.repeat(24)},interactInfo:{likedCount:'12',commentCount:'3'},type:'normal'}},
]}}}});
assert.equal(hydrated.cards.length,4);
assert.equal(hydrated.hydratedFeedCount,1);
assert.equal(hydrated.cards[3].fromHydratedFeeds,true);
assert.equal(hydrated.cards[3].title,'Page2 note');
assert.ok(hydrated.cards[3].url.includes('xsec_token=realTok123'));checks++;
console.log(`PASS: ${checks} background masonry-readiness cases; no Chrome/network or CSS mutation`);
