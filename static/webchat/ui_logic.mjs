export const createControlActivator = (
  activate, { cooldownMs = 350, setTimer = setTimeout } = {},
) => {
  let locked = false;
  return async (action) => {
    if (locked) return false;
    locked = true;
    try {
      await activate(action);
      return true;
    } finally {
      setTimer(() => {
        locked = false;
      }, cooldownMs);
    }
  };
};

export const classifyUriTarget = (href, currentOrigin = '') => {
  let url;
  try {
    url = new URL(href);
  } catch (_error) {
    return 'blocked';
  }
  if (url.protocol === 'tel:') return 'native';
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    return 'blocked';
  }
  if (url.searchParams.get('openExternalBrowser') === '1') {
    return 'external';
  }
  return (
    url.protocol === 'https:' || (currentOrigin && url.origin === currentOrigin)
  ) ? 'embedded' : 'blocked';
};

export const createVideoPlaybackController = ({
  play,
  pause,
  isPaused,
}) => {
  const start = () => {
    try {
      const result = play();
      result?.catch?.(() => {});
    } catch (_error) {
      // 次の利用者tapで再試行できるため、ここでは表示を増やさない。
    }
  };

  const toggle = () => {
    if (isPaused()) {
      start();
    } else {
      pause();
    }
  };

  return { start, toggle };
};

export const createHorizontalDragController = ({
  getScrollLeft,
  setScrollLeft,
  threshold = 6,
  setTimer = setTimeout,
}) => {
  let pointerId = null;
  let startX = 0;
  let startScrollLeft = 0;
  let dragging = false;
  let suppressClick = false;

  const pointerDown = ({
    pointerId: nextPointerId,
    clientX,
    button,
    pointerType,
    scrollable,
  }) => {
    if (
      pointerId !== null || pointerType !== 'mouse' || button !== 0
      || !scrollable
    ) return false;
    pointerId = nextPointerId;
    startX = clientX;
    startScrollLeft = getScrollLeft();
    dragging = false;
    return true;
  };

  const pointerMove = ({ pointerId: currentPointerId, clientX }) => {
    if (currentPointerId !== pointerId) {
      return { handled: false, dragging: false };
    }
    const distance = clientX - startX;
    if (!dragging && Math.abs(distance) < threshold) {
      return { handled: true, dragging: false };
    }
    dragging = true;
    setScrollLeft(startScrollLeft - distance);
    return { handled: true, dragging: true };
  };

  const reset = () => {
    pointerId = null;
    dragging = false;
  };

  const pointerUp = (currentPointerId) => {
    if (currentPointerId !== pointerId) return false;
    const wasDragging = dragging;
    if (wasDragging) {
      suppressClick = true;
      setTimer(() => {
        suppressClick = false;
      }, 0);
    }
    reset();
    return wasDragging;
  };

  const pointerCancel = (currentPointerId) => {
    if (currentPointerId !== pointerId) return false;
    reset();
    return true;
  };

  const consumeClick = () => {
    if (!suppressClick) return false;
    suppressClick = false;
    return true;
  };

  return {
    pointerDown,
    pointerMove,
    pointerUp,
    pointerCancel,
    consumeClick,
  };
};

export const createBottomResizeFollower = ({
  getScrollTop,
  getClientHeight,
  getScrollHeight,
  isFollowing,
  scrollToBottom,
  threshold = 64,
}) => {
  let previousScrollHeight = getScrollHeight();

  const sync = () => {
    const currentScrollHeight = getScrollHeight();
    const wasAtBottom = isFollowing()
      || getScrollTop() + getClientHeight()
        >= previousScrollHeight - threshold;
    previousScrollHeight = currentScrollHeight;
    if (!wasAtBottom) return false;
    scrollToBottom();
    return true;
  };

  const refresh = () => {
    previousScrollHeight = getScrollHeight();
  };

  return { sync, refresh };
};

export const createVideoCompletionQueue = ({
  send,
  getStatus,
  beforeSend = () => {},
  enqueueTask = queueMicrotask,
}) => {
  const completed = new Set();
  const pending = new Map();
  let flushing = false;

  const flush = async () => {
    if (flushing || getStatus() === 'sending' || pending.size === 0) {
      return false;
    }
    flushing = true;
    const [messageId, action] = pending.entries().next().value;
    let removePending = false;
    try {
      beforeSend();
      await send(action);
      removePending = true;
    } catch (error) {
      // client側のrequestが先に始まった場合だけ、readyへ戻った後に再試行する。
      if (error?.code !== 'request-in-flight') removePending = true;
    } finally {
      if (removePending) {
        pending.delete(messageId);
        completed.add(messageId);
      }
      flushing = false;
      if (removePending && pending.size > 0 && getStatus() !== 'sending') {
        enqueueTask(() => {
          flush();
        });
      }
    }
    return removePending;
  };

  const enqueue = (messageId, action) => {
    if (
      !messageId || !action || completed.has(messageId)
      || pending.has(messageId)
    ) return false;
    pending.set(messageId, action);
    flush();
    return true;
  };

  return { enqueue, flush };
};


export function richmenuOpenState(stored, menu) {
  return stored?.id === menu.id && typeof stored.open === 'boolean' ? stored.open : menu.selected;
}

// 画像の拡大表示で、全体表示に対する「拡大」の倍率。
export const IMAGE_ZOOM_SCALE = 2;

// 拡大後のscroll位置。切替前に押した点が画像のどの割合(fraction)にあったかから、
// 切替後も枠の同じ位置(view: 枠の端からの距離)に残る値を返す。範囲外はbrowserが丸める。
export const anchoredScroll = ({ fraction, offset, size, view }) => (
  offset + Math.min(1, Math.max(0, fraction)) * size - view
);

const ZOOM_KEY_STEPS = {
  ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1],
};

// 画像の拡大表示の「全体」と「拡大」を、押す・2本指・Ctrl＋ホイール・＋／−で切り替える。
// 拡大中、指とホイールの移動はブラウザーへ任せ、マウスのドラッグは自前で動かす。
export const createImageZoomController = ({
  apply,
  getScroll,
  setScroll,
  scrollByKey,
  isReady = () => true,
  now = () => performance.now(),
  quietMs = 350,
  moveThreshold = 10,
  wheelIntervalMs = 450,
  pinchIn = 1.18,
  pinchOut = 0.85,
}) => {
  let level = 'fit';
  let changedAt = now();
  let press = null;
  let pinch = null;
  // ピンチ計算を終えた後も、最後の1本を離すまでは画像clickを数えない。
  let multiTouch = false;
  let pinchEndedAt = -Infinity;
  let wheelAt = -Infinity;

  const set = (next, point = null) => {
    if (next === level || !isReady()) return false;
    level = next;
    changedAt = now();
    // 切替をまたいで移動を続けない。
    if (press) press.canPan = false;
    apply(next, point);
    return true;
  };
  // 開いた直後・切り替えた直後の押しは数えない(ダブルタップの癖で2段変えない)。
  const toggle = (point = null) => (
    now() - changedAt >= quietMs && set(level === 'fit' ? 'zoom' : 'fit', point)
  );
  const pan = (dx, dy) => {
    const { left, top, maxLeft, maxTop } = getScroll();
    const target = {
      left: Math.max(0, Math.min(maxLeft, left + dx)),
      top: Math.max(0, Math.min(maxTop, top + dy)),
    };
    setScroll(target);
    return target;
  };
  const gap = ([a, b]) => Math.hypot(a.x - b.x, a.y - b.y);
  const midpoint = ([a, b]) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

  return {
    level: () => level,
    toggle,
    // 画像を押した。押してから動かした場合は押したことにしない。
    pressImage: (point) => !multiTouch && now() - pinchEndedAt >= quietMs
      && !press?.moved && toggle(point),
    pressMoved: () => Boolean(press?.moved),

    pointerDown({ pointerId, x, y, isPrimary = true, pointerType = 'mouse', button = 0 }) {
      if (!isPrimary) {
        // 2本目の指が触れたら移動をやめ、この押しも数えない。
        if (press) {
          press.moved = true;
          press.canPan = false;
        }
        return;
      }
      const canPan = level === 'zoom' && pointerType === 'mouse' && button === 0;
      press = { pointerId, x, y, moved: false, ended: false, canPan };
    },
    pointerMove({ pointerId, x, y }) {
      if (!press || press.pointerId !== pointerId || press.ended) return false;
      const dx = press.x - x;
      const dy = press.y - y;
      if (!press.moved) {
        if (Math.hypot(dx, dy) <= moveThreshold) return false;
        press.moved = true;
      }
      if (!press.canPan) return false;
      // 端で止まったり枠が変わったりしても、今の表示位置から動かす。
      const target = pan(dx, dy);
      const actual = getScroll();
      // 端を越えた分は除き、スクロール位置の丸めで失われた端数だけを繰り越す。
      press.x = x + (target.left - actual.left);
      press.y = y + (target.top - actual.top);
      return true;
    },
    pointerEnd(pointerId, canceled = false) {
      if (!press || press.pointerId !== pointerId || press.ended) return false;
      const panned = press.moved && press.canPan;
      // ブラウザーが指の移動を引き取ると、移動量を受け取る前にcancelされることがある。
      if (canceled) press.moved = true;
      press.ended = true;
      press.canPan = false;
      return panned;
    },

    // 2本指は、指の間隔が広がるか狭まったところで、1回の操作につき1段だけ切り替える。
    touchStart(points) {
      if (points.length < 2) return;
      multiTouch = true;
      if (!pinch) pinch = { gap: gap(points), done: false };
    },
    touchMove(points) {
      if (points.length < 2) return false;
      multiTouch = true;
      if (!pinch) pinch = { gap: gap(points), done: false };
      if (!pinch.done && pinch.gap > 0) {
        const scale = gap(points) / pinch.gap;
        if (scale > pinchIn && level === 'fit') pinch.done = set('zoom', midpoint(points));
        else if (scale < pinchOut && level === 'zoom') pinch.done = set('fit', midpoint(points));
      }
      // ページ全体の拡大へ渡さない。
      return true;
    },
    touchEnd(remaining) {
      if (remaining < 2) pinch = null;
      if (remaining === 0 && multiTouch) {
        multiTouch = false;
        pinchEndedAt = now();
      }
    },

    // Ctrl＋ホイール(トラックパッドのピンチを含む)は、成功した切替から一定時間待つ。
    // Ctrlなしのホイールは扱わず、拡大中の枠のスクロールとしてブラウザーへ任せる。
    wheel({ ctrlKey, deltaY = 0 }, point = null) {
      if (!ctrlKey) return false;
      const fresh = now() - wheelAt >= wheelIntervalMs;
      if (fresh && deltaY !== 0 && set(deltaY < 0 ? 'zoom' : 'fit', point)) wheelAt = now();
      return true;
    },

    // ＋／−で切り替え、拡大中は矢印キーで動かす。ブラウザーの拡大(Ctrl等との組合せ)は奪わない。
    key({ key, repeat = false, ctrlKey = false, metaKey = false, altKey = false }) {
      if (ctrlKey || metaKey || altKey) return false;
      if (key === '+' || key === '=') {
        set('zoom');
        return true;
      }
      if (key === '-') {
        set('fit');
        return true;
      }
      const step = ZOOM_KEY_STEPS[key];
      if (!step || level !== 'zoom') return false;
      scrollByKey(step[0], step[1], repeat);
      return true;
    },
  };
};
