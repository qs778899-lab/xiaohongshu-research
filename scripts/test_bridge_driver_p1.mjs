// Offline tests for P1 driver upgrades: structured card titles (no badge overwrite),
// filter slicing (noteType/timeWindow), /search_result_ai capture, empty author profile detection,
// and read-only public video stream extraction from __INITIAL_STATE__.
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {inspectDom, advanceDom, selectResults} from './xhs_bridge_driver.mjs';

const uid = '1'.repeat(24);
const authorId = '4'.repeat(24);
const noteId = '5'.repeat(24);
const query = 'Synthetic query';

function makeEl(extra = {}) {
  return {
    innerText: '',
    className: '',
    href: '',
    clientWidth: 1000,
    clientHeight: 600,
    scrollHeight: 1800,
    scrollTop: 0,
    isConnected: true,
    parentElement: null,
    style: {display: 'block', visibility: 'visible', opacity: '1', overflowY: 'visible', position: 'relative', transform: 'none'},
    rect: {x: 0, y: 0, width: 1000, height: 600},
    getClientRects() { return [this.rect]; },
    getBoundingClientRect() { return this.rect; },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    contains() { return false; },
    ...extra,
  };
}

// 1. most_commented card title is NOT overwritten by trailing comment count badge link.
{
  const scroller = makeEl({style: {display: 'block', visibility: 'visible', opacity: '1', overflowY: 'auto'}});
  const scope = makeEl({parentElement: scroller});
  const cardUrl = `https://www.xiaohongshu.com/search_result/${noteId}?xsec_token=synthetic`;
  const titleEl = makeEl({href: cardUrl, className: 'title', innerText: 'Real Patient Experience Title'});
  const authorEl = makeEl({innerText: 'SyntheticAuthor'});
  const authorLink = makeEl({href: `https://www.xiaohongshu.com/user/profile/${authorId}`});
  const likeEl = makeEl({innerText: '23'});
  const commentEl = makeEl({innerText: '108'});
  const badgeLink = makeEl({href: cardUrl, className: 'comment-badge', innerText: '108'});
  const coverLink = makeEl({href: cardUrl, className: 'cover', innerText: ''});
  const wrapper = makeEl({
    parentElement: scope,
    querySelector(sel) {
      if (sel.includes('a.title')) return titleEl;
      if (sel.includes('.author .name')) return authorEl;
      if (sel.includes('/user/profile/')) return authorLink;
      if (sel.includes('like')) return likeEl;
      if (sel.includes('comment')) return commentEl;
      return null;
    },
  });
  for (const lnk of [coverLink, titleEl, badgeLink]) lnk.closest = () => wrapper;
  scope.contains = n => n === wrapper;
  scope.querySelectorAll = sel => (sel === 'a[href]' ? [coverLink, titleEl, badgeLink] : []);

  const me = makeEl({innerText: '我', href: `https://www.xiaohongshu.com/user/profile/${uid}`});
  const document = {
    hidden: true,
    scrollingElement: scroller,
    querySelector: () => null,
    querySelectorAll(sel) {
      if (sel === 'a[href*="/user/profile/"]') return [me];
      if (sel === '.feeds-container,.search-result-container') return [scope];
      return [];
    },
  };
  const ctx = {URL, document, location: {href: `https://www.xiaohongshu.com/search_result/?keyword=${encodeURIComponent(query)}`},
    window: {innerWidth: 1280, innerHeight: 800}, getComputedStyle: n => n.style};
  vm.createContext(ctx);
  vm.runInContext(`const selectResults=${selectResults.toString()};globalThis.inspect=${inspectDom.toString()};`, ctx);
  const out = ctx.inspect({uid, stage: 'search', expectedPath: '/search_result/', query, backgroundText: true});
  assert.equal(out.error, undefined);
  assert.equal(out.cards.length, 1);
  assert.equal(out.cards[0].text, 'Real Patient Experience Title');
  assert.equal(out.cards[0].title, 'Real Patient Experience Title');
  assert.equal(out.cards[0].author, 'SyntheticAuthor');
  assert.equal(out.cards[0].commentText, '108');
  assert.equal(out.cards[0].likeText, '23');
}

// 2. Empty/private author profile returns explicitEnd=true + emptyProfileReason instead of CONTENT_LOADING.
{
  const scroller = makeEl({style: {display: 'block', visibility: 'visible', opacity: '1', overflowY: 'auto'}});
  const header = makeEl({innerText: 'SyntheticUser'});
  const emptyMsg = makeEl({innerText: '还没有发布笔记'});
  const container = makeEl({
    querySelectorAll: sel => (sel.includes('empty') ? [emptyMsg] : []),
  });
  const me = makeEl({innerText: '我', href: `https://www.xiaohongshu.com/user/profile/${uid}`});
  const document = {
    hidden: true,
    scrollingElement: scroller,
    body: container,
    querySelector(sel) {
      if (sel.includes('.user-info')) return header;
      if (sel.includes('.user-page')) return container;
      return null;
    },
    querySelectorAll(sel) {
      if (sel === 'a[href*="/user/profile/"]') return [me];
      return [];
    },
  };
  const ctx = {URL, document, location: {href: `https://www.xiaohongshu.com/user/profile/${authorId}`},
    window: {innerWidth: 1280, innerHeight: 800}, getComputedStyle: n => n.style};
  vm.createContext(ctx);
  vm.runInContext(`const selectResults=${selectResults.toString()};globalThis.inspect=${inspectDom.toString()};`, ctx);
  const out = ctx.inspect({uid, stage: 'author', expectedPath: `/user/profile/${authorId}`, backgroundText: true});
  assert.equal(out.error, undefined);
  assert.equal(out.explicitEnd, true);
  assert.equal(out.emptyProfile, true);
  assert.equal(out.emptyProfileReason, 'no_public_notes');
  assert.equal(out.cards.length, 0);
}

// 3. /search_result_ai extracts cited cards and bounded aiSummary.
{
  const scroller = makeEl({style: {display: 'block', visibility: 'visible', opacity: '1', overflowY: 'auto'}});
  const citedLink = makeEl({
    href: `https://www.xiaohongshu.com/explore/${noteId}?xsec_token=synthetic`,
    innerText: 'Cited Experience Note',
  });
  const aiRoot = makeEl({
    innerText: 'Synthetic AI summary citing user reviews.',
    querySelectorAll: sel => (sel === 'a[href]' ? [citedLink] : []),
  });
  const me = makeEl({innerText: '我', href: `https://www.xiaohongshu.com/user/profile/${uid}`});
  const document = {
    hidden: true,
    scrollingElement: scroller,
    querySelector: sel => (sel.includes('search-ai') ? aiRoot : null),
    querySelectorAll(sel) {
      if (sel === 'a[href*="/user/profile/"]') return [me];
      return [];
    },
  };
  const ctx = {URL, document, location: {href: `https://www.xiaohongshu.com/search_result_ai?keyword=${encodeURIComponent(query)}`},
    window: {innerWidth: 1280, innerHeight: 800}, getComputedStyle: n => n.style};
  vm.createContext(ctx);
  vm.runInContext(`const selectResults=${selectResults.toString()};globalThis.inspect=${inspectDom.toString()};`, ctx);
  const out = ctx.inspect({uid, stage: 'search', expectedPath: '/search_result_ai', query, backgroundText: true});
  assert.equal(out.error, undefined);
  assert.equal(out.aiSearchRoute, true);
  assert.equal(out.explicitEnd, true);
  assert.equal(out.cards.length, 1);
  assert.equal(out.cards[0].text, 'Cited Experience Note');
  assert.match(out.aiSummary, /Synthetic AI summary/);
}

// 4. Body capture extracts allowlisted xhscdn videoStreams (preferring audible) and ignores foreign hosts.
{
  const desc = makeEl({innerText: 'Video note body text'});
  const title = makeEl({innerText: 'Video note title'});
  const scope = makeEl({
    querySelector: sel => (sel.includes('#detail-desc') ? desc : sel.includes('#detail-title') ? title : null),
  });
  const me = makeEl({innerText: '我', href: `https://www.xiaohongshu.com/user/profile/${uid}`});
  const document = {
    hidden: true,
    scrollingElement: makeEl(),
    querySelector: sel => (sel.includes('.note-container') ? scope : null),
    querySelectorAll(sel) {
      if (sel === 'a[href*="/user/profile/"]') return [me];
      return [];
    },
  };
  const initState = {
    note: {
      noteDetailMap: {
        [noteId]: {
          note: {
            video: {
              capa: {duration: 42},
              media: {
                stream: {
                  h264: [
                    {masterUrl: 'https://evil.example/bad.mp4', width: 1080, height: 1920, audioChannels: 2},
                    {masterUrl: 'https://sns-video-bd.xhscdn.com/stream/silent.mp4', width: 1080, height: 1920, audioChannels: 0},
                    {masterUrl: 'https://sns-video-bd.xhscdn.com/stream/audible.mp4', width: 720, height: 1280, audioChannels: 2},
                  ],
                },
              },
            },
          },
        },
      },
    },
  };
  const ctx = {URL, document, location: {href: `https://www.xiaohongshu.com/explore/${noteId}`},
    window: {innerWidth: 1280, innerHeight: 800, __INITIAL_STATE__: initState}, getComputedStyle: n => n.style};
  vm.createContext(ctx);
  vm.runInContext(`const selectResults=${selectResults.toString()};globalThis.inspect=${inspectDom.toString()};`, ctx);
  const out = ctx.inspect({uid, stage: 'body', expectedPath: `/explore/${noteId}`, backgroundText: true});
  assert.equal(out.error, undefined);
  assert.equal(out.videoDuration, 42);
  assert.equal(out.videoStreams.length, 2);
  assert.equal(out.videoStreams[0].master_url, 'https://sns-video-bd.xhscdn.com/stream/audible.mp4');
  assert.ok(out.videoStreams.every(s => s.master_url.includes('xhscdn.com')));
}

// 5. advanceDom filter slicing (noteType + timeWindow).
{
  globalThis.GUARD = () => ({});
  let panelOpen = true;
  const activeSet = new Set(['综合']);
  const labels = ['综合', '最新', '图文', '视频', '一周内', '半年内'];
  const choices = labels.map(label => ({
    innerText: label,
    getClientRects: () => [{}],
    contains: () => false,
    click() { activeSet.add(label); },
  }));
  const panel = {
    getClientRects: () => [{}],
    querySelectorAll(sel) {
      if (sel === 'span,div,button') return choices;
      if (sel === '.active,[aria-checked="true"]') return choices.filter(c => activeSet.has(c.innerText));
      return [];
    },
  };
  globalThis.document = {
    querySelectorAll(sel) {
      if (sel === '.filter-container,.filter-panel') return panelOpen ? [panel] : [];
      return [];
    },
  };
  const r1 = advanceDom({stage: 'search', noteType: 'image'});
  assert.equal(r1.action, 'filter_clicked');
  assert.equal(r1.label, '图文');
  assert.equal(advanceDom({stage: 'search', noteType: 'image'}).action, 'filter_already_selected');
  const r2 = advanceDom({stage: 'search', timeWindow: 'half_year'});
  assert.equal(r2.action, 'filter_clicked');
  assert.equal(r2.label, '半年内');
  assert.equal(advanceDom({stage: 'search', timeWindow: 'unknown_window'}).error, 'SORT_CONTROL_UNAVAILABLE');
}

console.log('PASS: P1 driver tests (card titles, empty author profile, ai_search, videoStreams, filter slicing)');
