import { _createWebchatSession, WebchatClientError } from './index.js';
import { createTrialRuntime } from './trial-runtime.js';
import { resolveLiffLink } from './liff-host.js';

// 媒体と登録ページだけを解決し、台詞中のURLやラベルには触れない。
const urlFields = new Set(['url', 'href', 'uri', 'image_url', 'icon_url', 'original_url', 'preview_url', 'poster_url']);
function resolveUrls(value, base, apps) {
  if (Array.isArray(value)) return value.map(child => resolveUrls(child, base, apps));
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(Object.entries(value).map(([key, child]) => {
    if (urlFields.has(key) && typeof child === 'string' && child) {
      // LIFFの登録パスと対応するリンクは、表示画面で選択するまで絶対化しない。
      const liffPath = child.startsWith('/') && !child.startsWith('//') && (
        (key === 'url' && apps.includes(value))
        || (key === 'href' && value.type === 'uri' && resolveLiffLink(child, apps, base.origin))
      );
      return [key, liffPath ? child : new URL(child, base).href];
    }
    return [key, resolveUrls(child, base, apps)];
  }));
}

export function createTrialClient({ bot, programUrl, fetch: fetchImpl = globalThis.fetch?.bind(globalThis), indexedDB, storage } = {}) {
  if (!bot || !programUrl) throw new TypeError('botとprogramUrlが必要です');
  let runtime = null;
  const local = {
    async prepare() {
      if (runtime) return;
      try {
        const url = new URL(programUrl, globalThis.location?.href);
        const response = await fetchImpl(url.href, { credentials: 'omit', cache: 'no-cache' });
        if (!response.ok) throw new Error();
        const source = await response.json();
        const program = resolveUrls(source, url, Object.values(source.liff_apps || {}));
        if (program.bot !== bot) throw new Error();
        runtime = createTrialRuntime(program);
      } catch (cause) {
        if (cause instanceof WebchatClientError) throw cause;
        throw new WebchatClientError('体験版データを読み込めません。ページを読み込み直してください。', { code: 'invalid-scenario' });
      }
    },
    restore: head => runtime.restore(head),
    execute: body => runtime.execute(body),
  };
  return _createWebchatSession({ bot, indexedDB, storage }, local);
}
