import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { resolveLiffLink } from '../webchat-client/liff-host.js';

import {
  IMAGE_ZOOM_SCALE,
  anchoredScroll,
  classifyUriTarget,
  createBottomResizeFollower,
  createControlActivator,
  createHorizontalDragController,
  createImageZoomController,
  createVideoPlaybackController,
  createVideoCompletionQueue,
} from '../static/webchat/ui_logic.mjs';

test('参照UIはURLの入口名だけを初回startへ渡す', async () => {
  const source = readFileSync(new URL('../static/webchat/app.js', import.meta.url), 'utf8');
  const start = source.indexOf('const startChat =');
  const end = source.indexOf('const scroller =');
  for (const [query, expected] of [['', undefined], ['?entry=return', { entry: 'return' }], ['?entry=', { entry: '' }]]) {
    const calls = [];
    const startChat = new Function('client', 'location', `${source.slice(start, end)}\nreturn startChat;`)(
      { start: async options => { calls.push(options); } }, { href: `https://chat.example.test/${query}` });
    await startChat();
    assert.deepEqual(calls, [expected]);
  }
});

test('未知の入口では自動で開始せず通常入口から始める操作を表示する', async () => {
  const source = readFileSync(new URL('../static/webchat/app.js', import.meta.url), 'utf8');
  const start = source.indexOf('const syncBanner =');
  const end = source.indexOf('// ---- スクロール制御 ----', start);
  let action, resets = 0;
  const errorElement = { append(button) { action = button; } };
  const syncBanner = new Function('client', 'setPill', 'noticeElement', 'errorElement', 'bannerElement',
    'pillAction', `${source.slice(start, end)}\nreturn syncBanner;`)(
    { reset: async () => { resets++; } }, () => {}, { hidden: true }, errorElement, {},
    (label, handler) => ({ label, handler }));
  syncBanner({ error: { code: 'invalid-entry', message: '入口がありません' }, turns: [] });
  assert.equal(resets, 0);
  assert.equal(action.label, '最初から');
  await action.handler();
  assert.equal(resets, 1);
});

test('全画面遷移は明示的に許可した登録アプリのiframeだけに付ける', () => {
  const source = readFileSync(new URL('../static/webchat/app.js', import.meta.url), 'utf8');
  const start = source.indexOf('const openLinkViewer =');
  const end = source.indexOf('mediaViewerClose.addEventListener', start);
  const apps = [
    { id: 'default', url: 'https://pages.example.test/default' },
    { id: 'disabled', url: 'https://pages.example.test/disabled', allow_top_navigation: false },
    { id: 'enabled', url: 'https://pages.example.test/enabled', allow_top_navigation: true },
  ];
  let shown;
  const document = { createElement: () => ({ setAttribute(name, value) { this[name] = value; } }) };
  const open = new Function('document', 'client', 'location', 'resolveLiffLink', 'attachLiffFrame', 'mediaViewer',
    'showMediaViewer', 'closeMediaViewer', `let actionLock = false, liffConnection;\n${source.slice(start, end)}\nreturn openLinkViewer;`)(
    document, { getSnapshot: () => ({ liffApps: apps, status: 'ready' }) },
    { origin: 'https://chat.example.test' }, resolveLiffLink,
    () => ({}), { hasAttribute: () => false }, frame => { shown = frame; }, () => {});
  for (const app of [...apps, { id: 'unregistered', url: 'https://other.example.test/page' }]) {
    open(app.url, '開く', null, false);
    const tokens = shown.sandbox.split(' ');
    assert.equal(tokens.includes('allow-top-navigation-by-user-activation'), app.id === 'enabled');
    assert.equal(tokens.includes('allow-popups'), app.id !== 'unregistered');
    assert.equal(tokens.includes('allow-top-navigation'), false);
  }
});

test('URIは通常HTTPSを埋込み外部指定を新規tabへ分類する', () => {
  assert.equal(classifyUriTarget('https://example.test/path'), 'embedded');
  assert.equal(classifyUriTarget(
    'https://example.test/path?openExternalBrowser=1#section'), 'external');
  assert.equal(classifyUriTarget(
    'https://example.test/path?openExternalBrowser=0'), 'embedded');
  assert.equal(classifyUriTarget('tel:09001234567'), 'native');
  assert.equal(classifyUriTarget('http://example.test/path'), 'blocked');
  assert.equal(classifyUriTarget(
    'http://127.0.0.1:8765/path', 'http://127.0.0.1:8765'), 'embedded');
  assert.equal(classifyUriTarget(
    'http://example.test/path?openExternalBrowser=1'), 'external');
  assert.equal(classifyUriTarget('javascript:alert(1)'), 'blocked');
});

test('登録LIFFでも外部指定を優先し、通常リンクとlocal HTTPの埋込みを維持する', () => {
  const source = readFileSync(new URL('../static/webchat/app.js', import.meta.url), 'utf8');
  const start = source.indexOf('const linkAttributes =');
  const end = source.indexOf('const richmenuStorageKey =');
  assert.ok(start >= 0 && end > start);
  const apps = [
    { id: 'room', url: 'https://pages.example.test/app/', liff_id: '123-room', match: 'prefix' },
    { id: 'local', url: 'http://127.0.0.1:8766/app/' },
    { id: 'relative', url: '/room/', match: 'prefix' },
  ];
  const document = { createElement: (tag) => ({ tag, dataset: {}, setAttribute() {}, addEventListener() {} }) };
  const origin = 'http://127.0.0.1:8765';
  const uriControl = new Function('document', 'client', 'resolveLiffLink', 'classifyUriTarget', 'location',
    `${source.slice(start, end)}\nreturn uriControl;`)(document, { getSnapshot: () => ({ liffApps: apps }) },
    resolveLiffLink, classifyUriTarget, { origin });
  for (const [href, mode] of [
    ['https://pages.example.test/app/words/?openExternalBrowser=1#item', 'external'],
    ['https://liff.line.me/123-room/words/?openExternalBrowser=1#item', 'external'],
    ['http://127.0.0.1:8766/app/?openExternalBrowser=1', 'external'],
    ['/room/words/?openExternalBrowser=1#item', 'external'],
    ['https://pages.example.test/app/words/', 'embedded'],
    ['https://liff.line.me/123-room/words/', 'embedded'],
    ['http://127.0.0.1:8766/app/', 'embedded'],
    ['/room/words/', 'embedded'],
    ['/unregistered/', 'blocked'],
    ['http://127.0.0.1:8766/unregistered/', 'blocked'],
  ]) {
    const control = uriControl({ type: 'uri', href, label: '開く' }, 'card-action');
    assert.equal(control.dataset.linkMode, mode, href);
    assert.equal(control.tag, mode === 'external' ? 'a' : 'button', href);
    if (mode === 'external') {
      assert.equal(control.href, href.startsWith('/') ? origin + href : href);
      assert.equal(control.target, '_blank');
      assert.equal(control.rel, 'noopener noreferrer');
    }
  }
});

test('controlなし動画は開始しtapごとに一時停止と再生を切り替える', () => {
  let paused = true;
  let playCalls = 0;
  let pauseCalls = 0;
  const controller = createVideoPlaybackController({
    isPaused: () => paused,
    play: () => {
      playCalls += 1;
      paused = false;
      return Promise.resolve();
    },
    pause: () => {
      pauseCalls += 1;
      paused = true;
    },
  });

  controller.start();
  assert.equal(playCalls, 1);
  controller.toggle();
  assert.equal(pauseCalls, 1);
  controller.toggle();
  assert.equal(playCalls, 2);
});

test('同じcontrolの二重発火だけを抑止し新controlは止めない', async () => {
  const calls = [];
  const timers = [];
  const options = {
    setTimer: (callback) => timers.push(callback),
  };
  const first = createControlActivator(async (value) => {
    calls.push(value);
  }, options);
  const next = createControlActivator(async (value) => {
    calls.push(value);
  }, options);

  assert.equal(await first('old'), true);
  assert.equal(await first('duplicate'), false);
  assert.equal(await next('new'), true);
  assert.deepEqual(calls, ['old', 'new']);

  timers.shift()();
  assert.equal(await first('old-again'), true);
  assert.deepEqual(calls, ['old', 'new', 'old-again']);
});

test('Quick Replyはmouse dragで横scrollしdrag後のclickを抑止する', () => {
  let scrollLeft = 40;
  const timers = [];
  const controller = createHorizontalDragController({
    getScrollLeft: () => scrollLeft,
    setScrollLeft: (value) => {
      scrollLeft = value;
    },
    setTimer: (callback) => timers.push(callback),
  });

  assert.equal(controller.pointerDown({
    pointerId: 1,
    clientX: 100,
    button: 0,
    pointerType: 'touch',
    scrollable: true,
  }), false);
  assert.equal(controller.pointerDown({
    pointerId: 1,
    clientX: 100,
    button: 0,
    pointerType: 'mouse',
    scrollable: true,
  }), true);
  assert.deepEqual(controller.pointerMove({
    pointerId: 1,
    clientX: 96,
  }), { handled: true, dragging: false });
  assert.equal(scrollLeft, 40);
  assert.deepEqual(controller.pointerMove({
    pointerId: 1,
    clientX: 70,
  }), { handled: true, dragging: true });
  assert.equal(scrollLeft, 70);
  assert.equal(controller.pointerUp(1), true);
  assert.equal(controller.consumeClick(), true);
  assert.equal(controller.consumeClick(), false);
  timers.shift()();

  assert.equal(controller.pointerDown({
    pointerId: 2,
    clientX: 100,
    button: 0,
    pointerType: 'mouse',
    scrollable: true,
  }), true);
  assert.equal(controller.pointerUp(2), false);
  assert.equal(controller.consumeClick(), false);
});

test('履歴の遅延resizeは変更前に最下部なら追従し上にいたら維持する', () => {
  let scrollTop = 600;
  let scrollHeight = 1000;
  let following = false;
  let calls = 0;
  const follower = createBottomResizeFollower({
    getScrollTop: () => scrollTop,
    getClientHeight: () => 400,
    getScrollHeight: () => scrollHeight,
    isFollowing: () => following,
    scrollToBottom: () => {
      calls += 1;
      scrollTop = scrollHeight - 400;
    },
  });

  scrollHeight = 1300;
  assert.equal(follower.sync(), true);
  assert.equal(calls, 1);
  assert.equal(scrollTop, 900);

  scrollTop = 400;
  scrollHeight = 1600;
  assert.equal(follower.sync(), false);
  assert.equal(calls, 1);
  assert.equal(scrollTop, 400);

  following = true;
  scrollHeight = 1500;
  assert.equal(follower.sync(), true);
  assert.equal(calls, 2);
  assert.equal(scrollTop, 1100);
});

test('動画完了actionは送信中を待ちmessageごとに一回だけ送る', async () => {
  let status = 'sending';
  const calls = [];
  const queue = createVideoCompletionQueue({
    getStatus: () => status,
    send: async (action) => calls.push(action.token),
  });

  assert.equal(queue.enqueue('video-1', { token: 'one' }), true);
  assert.equal(queue.enqueue('video-1', { token: 'one' }), false);
  assert.deepEqual(calls, []);

  status = 'ready';
  assert.equal(await queue.flush(), true);
  assert.deepEqual(calls, ['one']);
  assert.equal(queue.enqueue('video-1', { token: 'one' }), false);
});

test('client request開始との競合だけはpendingへ戻して再試行する', async () => {
  let attempts = 0;
  const queue = createVideoCompletionQueue({
    getStatus: () => 'ready',
    send: async () => {
      attempts += 1;
      if (attempts === 1) throw { code: 'request-in-flight' };
    },
  });

  queue.enqueue('video-1', { token: 'one' });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(attempts, 1);
  assert.equal(await queue.flush(), true);
  assert.equal(attempts, 2);
});

test('リッチメニューの開閉は同じ名前の利用者操作を維持する', async () => {
  const {richmenuOpenState} = await import('../static/webchat/ui_logic.mjs');
  assert.equal(richmenuOpenState(null, {id: 'main', selected: true}), true);
  assert.equal(richmenuOpenState({id: 'main', open: false}, {id: 'main', selected: true}), false);
  assert.equal(richmenuOpenState({id: 'old', open: false}, {id: 'main', selected: true}), true);
});

// limitはスクロールの上限。ブラウザーと同じく0から上限の範囲に収める。
const zoomHarness = ({ limit = { left: Infinity, top: Infinity }, round = (value) => value, ...options } = {}) => {
  let time = 0;
  const applied = [];
  const scroll = { left: 0, top: 0 };
  const clamp = (value, max) => Math.min(max, Math.max(0, value));
  const controller = createImageZoomController({
    apply: (level, point) => applied.push([level, point]),
    getScroll: () => ({ ...scroll, maxLeft: limit.left, maxTop: limit.top }),
    setScroll: ({ left, top }) => Object.assign(scroll, {
      left: clamp(round(left), limit.left), top: clamp(round(top), limit.top),
    }),
    now: () => time,
    ...options,
  });
  return { controller, applied, scroll, wait: (ms) => { time += ms; } };
};

test('画像の拡大は全体の2倍で、押した点が枠の同じ位置に残る', () => {
  assert.equal(IMAGE_ZOOM_SCALE, 2);
  // 幅448pxの全体表示で中央を押す → 896pxの拡大後も、その点を枠の224pxの位置に置く。
  assert.equal(anchoredScroll({ fraction: 0.5, offset: 0, size: 896, view: 224 }), 224);
  assert.equal(anchoredScroll({ fraction: 0.25, offset: 0, size: 896, view: 112 }), 112);
  // 画像の外の点は、近い端に寄せる。
  assert.equal(anchoredScroll({ fraction: -0.2, offset: 10, size: 896, view: 0 }), 10);
  assert.equal(anchoredScroll({ fraction: 1.4, offset: 0, size: 896, view: 448 }), 448);
});

test('端で止まった後に折り返すと、最初の動きから画像が追従する', () => {
  const { controller, scroll, wait } = zoomHarness({ limit: { left: 200, top: 300 } });
  wait(400);
  controller.toggle();
  Object.assign(scroll, { left: 40, top: 290 });
  controller.pointerDown({ pointerId: 1, x: 100, y: 100, pointerType: 'mouse' });
  // 右下へ100px動かすと、左は0、上は300で止まる。
  controller.pointerMove({ pointerId: 1, x: 200, y: 50 });
  assert.deepEqual(scroll, { left: 0, top: 300 });
  // 15px折り返すと、その分だけすぐ動く。
  controller.pointerMove({ pointerId: 1, x: 185, y: 65 });
  assert.deepEqual(scroll, { left: 15, top: 285 });
});

test('ドラッグ中に表示を調整しても、その位置から続けて動かせる', () => {
  const { controller, scroll } = zoomHarness();
  controller.key({ key: '+' });
  scroll.top = 100;
  controller.pointerDown({ pointerId: 1, x: 140, y: 180 });
  controller.pointerMove({ pointerId: 1, x: 140, y: 160 });
  assert.equal(scroll.top, 120);
  // 表示枠のリサイズによって、閲覧位置が変わった後も15pxだけ進む。
  scroll.top = 384;
  controller.pointerMove({ pointerId: 1, x: 140, y: 145 });
  assert.equal(scroll.top, 399);
});

test('高解像度画面で細かくドラッグしても、丸められた移動量を失わない', () => {
  const { controller, scroll } = zoomHarness({ round: Math.round });
  controller.key({ key: '+' });
  controller.pointerDown({ pointerId: 1, x: 100, y: 100 });
  controller.pointerMove({ pointerId: 1, x: 80, y: 80 });
  for (let step = 1; step <= 8; step += 1) {
    controller.pointerMove({ pointerId: 1, x: 80 - step / 2, y: 80 - step / 4 });
  }
  assert.deepEqual(scroll, { left: 24, top: 22 });
});

test('画像を押すと2段を切り替え、開いた直後・切替直後・動かした押しは数えない', () => {
  const { controller, applied, wait } = zoomHarness();
  assert.equal(controller.pressImage({ x: 1, y: 2 }), false);
  wait(349);
  assert.equal(controller.toggle(), false);
  wait(1);
  assert.equal(controller.pressImage({ x: 1, y: 2 }), true);
  assert.deepEqual(applied, [['zoom', { x: 1, y: 2 }]]);
  // ダブルタップの2回目は数えない。
  wait(200);
  assert.equal(controller.pressImage({ x: 1, y: 2 }), false);
  wait(200);
  controller.pointerDown({ pointerId: 1, x: 100, y: 100, pointerType: 'touch' });
  assert.equal(controller.pointerMove({ pointerId: 1, x: 106, y: 108 }), false);
  controller.pointerEnd(1);
  assert.equal(controller.pressMoved(), false);
  assert.equal(controller.pressImage(null), true);
  assert.equal(controller.level(), 'fit');
  wait(400);
  controller.pointerDown({ pointerId: 2, x: 100, y: 100, pointerType: 'mouse' });
  controller.pointerMove({ pointerId: 2, x: 111, y: 100 });
  controller.pointerEnd(2);
  assert.equal(controller.pressMoved(), true);
  assert.equal(controller.pressImage({ x: 0, y: 0 }), false);
  assert.equal(applied.length, 2);
});

test('指の移動はブラウザーに任せ、拡大中の左マウスドラッグで画像を動かす', () => {
  const { controller, scroll, wait } = zoomHarness();
  controller.pointerDown({ pointerId: 1, x: 100, y: 100 });
  assert.equal(controller.pointerMove({ pointerId: 1, x: 160, y: 40 }), false);
  assert.deepEqual(scroll, { left: 0, top: 0 });
  controller.pointerEnd(1);
  wait(400);
  controller.toggle();
  Object.assign(scroll, { left: 50, top: 60 });
  controller.pointerDown({ pointerId: 2, x: 100, y: 100, pointerType: 'touch' });
  assert.equal(controller.pointerMove({ pointerId: 2, x: 104, y: 100 }), false);
  assert.deepEqual(scroll, { left: 50, top: 60 });
  assert.equal(controller.pointerMove({ pointerId: 2, x: 130, y: 80 }), false);
  assert.equal(controller.pointerEnd(2), false);
  assert.equal(controller.pointerMove({ pointerId: 2, x: 0, y: 0 }), false);
  assert.deepEqual(scroll, { left: 50, top: 60 });
  controller.pointerDown({ pointerId: 3, x: 0, y: 0, pointerType: 'mouse', button: 2 });
  assert.equal(controller.pointerMove({ pointerId: 3, x: 50, y: 50 }), false);
  controller.pointerDown({ pointerId: 4, x: 0, y: 0, pointerType: 'mouse', button: 0 });
  assert.equal(controller.pointerMove({ pointerId: 4, x: -20, y: -20 }), true);
  assert.deepEqual(scroll, { left: 70, top: 80 });
  assert.equal(controller.pointerEnd(4), true);
  // 2本目の指が触れた押しは数えない。
  controller.pointerDown({ pointerId: 5, x: 0, y: 0, pointerType: 'touch' });
  controller.pointerDown({ pointerId: 6, x: 50, y: 0, pointerType: 'touch', isPrimary: false });
  assert.equal(controller.pointerMove({ pointerId: 5, x: 30, y: 30 }), false);
  assert.equal(controller.pressMoved(), true);
});

test('指の移動量が届く前にキャンセルされてもクリックを数えない', () => {
  const { controller, wait } = zoomHarness();
  controller.key({ key: '+' });
  wait(400);
  controller.pointerDown({ pointerId: 1, x: 50, y: 50, pointerType: 'touch' });
  controller.pointerEnd(1, true);
  assert.equal(controller.pressImage(null), false);
  assert.equal(controller.level(), 'zoom');
  controller.pointerDown({ pointerId: 2, x: 50, y: 50, pointerType: 'touch' });
  controller.pointerEnd(2);
  assert.equal(controller.pressImage(null), true);
});

test('2本指は1回の操作で1段だけ切り替え、ページの拡大へ渡さない', () => {
  const { controller, applied } = zoomHarness();
  const fingers = (gap) => [{ x: 100, y: 200 }, { x: 100 + gap, y: 200 }];
  assert.equal(controller.touchMove([{ x: 0, y: 0 }]), false);
  controller.touchStart(fingers(100));
  assert.equal(controller.touchMove(fingers(115)), true);
  assert.equal(applied.length, 0);
  assert.equal(controller.touchMove(fingers(120)), true);
  assert.deepEqual(applied, [['zoom', { x: 160, y: 200 }]]);
  // 同じ操作の中で狭めても戻さない。
  controller.touchMove(fingers(50));
  assert.equal(applied.length, 1);
  controller.touchEnd(1);
  controller.touchStart(fingers(100));
  controller.touchMove(fingers(90));
  assert.equal(applied.length, 1);
  controller.touchMove(fingers(84));
  assert.deepEqual(applied.at(-1), ['fit', { x: 142, y: 200 }]);
});

test('ピンチ中と最後の指を離した直後の画像clickを数えない', () => {
  const { controller, wait } = zoomHarness();
  controller.touchStart([{ x: 0, y: 0 }, { x: 100, y: 0 }]);
  controller.touchMove([{ x: 0, y: 0 }, { x: 120, y: 0 }]);
  wait(500);
  assert.equal(controller.pressImage(null), false);
  controller.touchEnd(1);
  wait(1000);
  assert.equal(controller.pressImage(null), false);
  controller.touchEnd(0);
  wait(150);
  controller.pointerDown({ pointerId: 1, x: 0, y: 0, pointerType: 'touch' });
  controller.pointerEnd(1);
  assert.equal(controller.pressImage(null), false);
  wait(199);
  assert.equal(controller.pressImage(null), false);
  wait(1);
  assert.equal(controller.pressImage(null), true);
  assert.equal(controller.level(), 'fit');
});

test('通常tapは終了直後に使え、2本指のcancel相当は最後の0本から抑止する', () => {
  const { controller, wait } = zoomHarness();
  wait(400);
  controller.touchStart([{ x: 0, y: 0 }]);
  controller.touchEnd(0);
  assert.equal(controller.pressImage(null), true);
  wait(500);
  // touchstartを取り逃した場合も、2本指のmoveから接触列を認識する。
  controller.touchMove([{ x: 0, y: 0 }, { x: 100, y: 0 }]);
  controller.touchEnd(1);
  wait(1000);
  // appはtouchcancelも、残っている指の本数でtouchEndへ渡す。
  controller.touchEnd(0);
  wait(349);
  assert.equal(controller.pressImage(null), false);
  wait(1);
  assert.equal(controller.pressImage(null), true);
});

test('ピンチの画像click抑止は専用ボタンのtoggleを止めない', () => {
  for (const released of [false, true]) {
    const { controller, wait } = zoomHarness();
    controller.touchStart([{ x: 0, y: 0 }, { x: 100, y: 0 }]);
    controller.touchMove([{ x: 0, y: 0 }, { x: 120, y: 0 }]);
    wait(500);
    if (released) controller.touchEnd(0);
    assert.equal(controller.pressImage(null), false);
    assert.equal(controller.toggle(), true);
  }
});

test('Ctrl＋ホイールは成功切替から待ち、Ctrlなしはブラウザーに任せる', () => {
  const { controller, applied, scroll, wait } = zoomHarness();
  assert.equal(controller.wheel({ ctrlKey: false, deltaY: 100 }), false);
  assert.equal(controller.wheel({ ctrlKey: true, deltaY: -3 }, { x: 5, y: 6 }), true);
  assert.deepEqual(applied, [['zoom', { x: 5, y: 6 }]]);
  // 待っている途中の入力で、次に切り替えられる時刻を延ばさない。
  wait(150);
  controller.wheel({ ctrlKey: true, deltaY: 4 });
  wait(150);
  controller.wheel({ ctrlKey: true, deltaY: 4 });
  assert.equal(applied.length, 1);
  // 拡大中も、Ctrlなしは既定のスクロールを止めず、位置を自前で変えない。
  const before = { ...scroll };
  assert.equal(controller.wheel({ ctrlKey: false, deltaX: 3, deltaY: 2 }), false);
  assert.deepEqual(scroll, before);
  wait(149);
  controller.wheel({ ctrlKey: true, deltaY: 2 });
  assert.equal(controller.level(), 'zoom');
  wait(1);
  controller.wheel({ ctrlKey: true, deltaY: 2 });
  assert.equal(controller.level(), 'fit');
});

test('Ctrl＋ホイールの無変化と未読込の入力は次の切替を待たせない', () => {
  let ready = false;
  const { controller, wait } = zoomHarness({ isReady: () => ready });
  controller.wheel({ ctrlKey: true, deltaY: -1 });
  wait(100);
  ready = true;
  controller.wheel({ ctrlKey: true, deltaY: -1 });
  assert.equal(controller.level(), 'zoom');
  for (let step = 0; step < 3; step++) {
    wait(150);
    controller.wheel({ ctrlKey: true, deltaY: -1 });
  }
  controller.wheel({ ctrlKey: true, deltaY: 1 });
  assert.equal(controller.level(), 'fit');
  for (let step = 0; step < 4; step++) {
    controller.wheel({ ctrlKey: true, deltaY: 1 });
    controller.wheel({ ctrlKey: true, deltaY: 0 });
    wait(150);
  }
  controller.wheel({ ctrlKey: true, deltaY: -1 });
  assert.equal(controller.level(), 'zoom');
});

test('＋／−で切り替え、拡大中は矢印キーで動かし、ブラウザーの拡大操作は奪わない', () => {
  const steps = [];
  const { controller, applied } = zoomHarness({ scrollByKey: (...args) => steps.push(args) });
  assert.equal(controller.key({ key: 'ArrowRight' }), false);
  assert.equal(controller.key({ key: '+', ctrlKey: true }), false);
  assert.equal(controller.key({ key: '=', metaKey: true }), false);
  assert.equal(applied.length, 0);
  assert.equal(controller.key({ key: '+' }), true);
  assert.deepEqual(applied, [['zoom', null]]);
  assert.equal(controller.key({ key: 'ArrowRight' }), true);
  assert.equal(controller.key({ key: 'ArrowDown', repeat: true }), true);
  assert.deepEqual(steps, [[1, 0, false], [0, 1, true]]);
  assert.equal(controller.key({ key: 'Enter' }), false);
  assert.equal(controller.key({ key: '-' }), true);
  assert.equal(controller.level(), 'fit');
});

test('画像を読み込む前は切り替えない', () => {
  let ready = false;
  const { controller, applied, wait } = zoomHarness({ isReady: () => ready });
  wait(400);
  assert.equal(controller.toggle(), false);
  controller.key({ key: '+' });
  assert.equal(applied.length, 0);
  ready = true;
  assert.equal(controller.toggle(), true);
});
