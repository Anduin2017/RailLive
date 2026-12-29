'use strict';

// Local-only favorites, recent viewing history, and global keyboard shortcuts.
// Pure helpers are exported via module.exports for Node unit testing.

const QUICK_FAV_KEY = 'rails.favorites.v1';
const QUICK_RECENT_KEY = 'rails.recent.v1';
const QUICK_FAV_MAX = 30;
const QUICK_RECENT_MAX = 12;
const QUICK_VALID_KINDS = new Set(['train', 'station', 'line']);
const QUICK_KIND_LABELS = {train: '车', station: '站', line: '线'};

function normalizeQuickItem(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const kind = typeof raw.kind === 'string' ? raw.kind.trim() : '';
  const id = typeof raw.id === 'string' ? raw.id.trim() : '';
  const label = typeof raw.label === 'string' ? raw.label.trim() : '';
  if (!QUICK_VALID_KINDS.has(kind) || !id || !label) return null;
  const sub = typeof raw.sub === 'string' ? raw.sub.trim() : '';
  return {kind, id, label, sub};
}

function quickItemKey(item) {
  return item ? `${item.kind}:${item.id}` : '';
}

function toggleFavoriteList(list, rawItem, maxItems = QUICK_FAV_MAX, nowMs = Date.now()) {
  const item = normalizeQuickItem(rawItem);
  const current = Array.isArray(list) ? list.filter(x => normalizeQuickItem(x)) : [];
  if (!item) return {list: current, favorited: false};
  const key = quickItemKey(item);
  const existingIdx = current.findIndex(x => quickItemKey(x) === key);
  if (existingIdx >= 0) {
    const next = current.filter((_, i) => i !== existingIdx);
    return {list: next, favorited: false};
  }
  const entry = {...item, savedAt: nowMs};
  const next = [entry, ...current].slice(0, maxItems);
  return {list: next, favorited: true};
}

function recordRecentList(list, rawItem, maxItems = QUICK_RECENT_MAX, nowMs = Date.now()) {
  const item = normalizeQuickItem(rawItem);
  const current = Array.isArray(list) ? list.filter(x => normalizeQuickItem(x)) : [];
  if (!item) return current;
  const key = quickItemKey(item);
  const deduped = current.filter(x => quickItemKey(x) !== key);
  return [{...item, viewedAt: nowMs}, ...deduped].slice(0, maxItems);
}

// Pure keyboard shortcut resolver so edge cases (IME, text inputs, dialogs, modifiers)
// can be verified deterministically without a live browser.
function resolveShortcutAction(eventLike, context = {}) {
  if (!eventLike || eventLike.defaultPrevented || eventLike.isComposing) return null;
  if (eventLike.ctrlKey || eventLike.metaKey || eventLike.altKey) return null;
  const key = typeof eventLike.key === 'string' ? eventLike.key : '';
  if (!key) return null;

  if (key === 'Escape') {
    if (context.theaterMode) return {action: 'exit-theater'};
    if (context.inDialog || context.pickingSpot) return null;
    if (context.queryFocused) return {action: 'blur-search'};
    if (context.panelWindow && context.panelWindow !== 'closed') return {action: 'close-panel'};
    return null;
  }

  if (context.inDialog || context.inEditable) return null;

  if (key === '/') {
    return eventLike.shiftKey ? null : {action: 'focus-search'};
  }
  if (key === '?') {
    return {action: 'toggle-help'};
  }
  if (key === '[' || key === '{') {
    return {action: 'step-time', deltaSec: eventLike.shiftKey || key === '{' ? -1800 : -300};
  }
  if (key === ']' || key === '}') {
    return {action: 'step-time', deltaSec: eventLike.shiftKey || key === '}' ? 1800 : 300};
  }
  if (eventLike.shiftKey || eventLike.repeat) return null;

  const lower = key.toLowerCase();
  if (lower === 'n') return {action: 'jump-live'};
  if (lower === 't') return {action: 'toggle-theme'};
  if (lower === 'h') return {action: 'toggle-trains'};
  if (lower === 'u') return {action: 'toggle-construction'};
  if (lower === 'c') return {action: 'toggle-clock'};
  if (lower === 'f') return {action: 'toggle-theater'};
  return null;
}

if (typeof document !== 'undefined') {
  window.quickAccess = (() => {
    let favorites = [];
    let recent = [];
    let installed = false;
    let toastTimer = null;
    const favButtons = new Set();

    function loadList(storageKey, maxItems) {
      try {
        const parsed = JSON.parse(localStorage.getItem(storageKey) || '[]');
        if (!Array.isArray(parsed)) return [];
        const out = [];
        const seen = new Set();
        for (const raw of parsed) {
          const item = normalizeQuickItem(raw);
          if (!item) continue;
          const k = quickItemKey(item);
          if (seen.has(k)) continue;
          seen.add(k);
          out.push({...item, savedAt: raw.savedAt || 0, viewedAt: raw.viewedAt || 0});
          if (out.length >= maxItems) break;
        }
        return out;
      } catch {
        return [];
      }
    }

    function persist(storageKey, list) {
      try {
        localStorage.setItem(storageKey, JSON.stringify(list));
      } catch {
        // Ignore storage quota or private-mode restrictions; keep in-memory state active.
      }
    }

    function showToast(message) {
      const box = document.querySelector('#quick-toast');
      if (!box || !message) return;
      box.textContent = message;
      box.hidden = false;
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => {
        box.hidden = true;
      }, 1700);
    }

    function isFavorite(kind, id) {
      const key = `${kind}:${id}`;
      return favorites.some(item => quickItemKey(item) === key);
    }

    function syncFavButton(button, entity) {
      const active = isFavorite(entity.kind, entity.id);
      button.setAttribute('aria-pressed', String(active));
      button.textContent = active ? '★ 已收藏' : '☆ 收藏';
      button.title = active ? '取消收藏' : '加入本地收藏夹';
    }

    function syncFavButtons() {
      for (const entry of favButtons) {
        if (!entry.button.isConnected) {
          favButtons.delete(entry);
          continue;
        }
        syncFavButton(entry.button, entry.entity);
      }
    }

    async function openItem(item) {
      if (!item) return;
      const fallbackSearch = () => {
        if (typeof search === 'function' && item.label) search(item.label);
      };
      if (item.kind === 'train' && typeof showTrip === 'function') {
        try {
          if (typeof get === 'function') await get('/api/trip/' + encodeURIComponent(item.id));
          void showTrip(item.id);
        } catch {
          fallbackSearch();
        }
      } else if (item.kind === 'station' && typeof showStation === 'function') {
        try {
          if (typeof get === 'function') await get('/api/station/' + encodeURIComponent(item.id));
          void showStation(item.id);
        } catch {
          fallbackSearch();
        }
      } else if (item.kind === 'line' && typeof showLine === 'function') {
        try {
          if (typeof get === 'function') await get('/api/line/' + encodeURIComponent(item.id));
          void showLine(item.id);
        } catch {
          fallbackSearch();
        }
      }
    }

    function toggleFavorite(rawItem, announce = true) {
      const item = normalizeQuickItem(rawItem);
      if (!item) return false;
      const result = toggleFavoriteList(favorites, item, QUICK_FAV_MAX);
      favorites = result.list;
      persist(QUICK_FAV_KEY, favorites);
      syncFavButtons();
      renderStrip();
      if (announce) showToast(result.favorited ? `已收藏 ${item.label}` : `已取消收藏 ${item.label}`);
      return result.favorited;
    }

    function removeFavorite(kind, id) {
      const target = favorites.find(item => item.kind === kind && item.id === id);
      if (!target) return;
      toggleFavorite(target, true);
    }

    function recordRecent(rawItem) {
      const item = normalizeQuickItem(rawItem);
      if (!item) return;
      recent = recordRecentList(recent, item, QUICK_RECENT_MAX);
      persist(QUICK_RECENT_KEY, recent);
      renderStrip();
    }

    function clearRecent() {
      recent = [];
      persist(QUICK_RECENT_KEY, recent);
      renderStrip();
      showToast('已清空最近查看');
    }

    function createChip(item, removable) {
      const wrap = el('span', null, null, 'quick-chip-wrap');
      const btn = action(wrap, null, () => openItem(item), 'quick-chip');
      btn.dataset.quickKind = item.kind;
      btn.dataset.quickId = item.id;
      if (item.sub) btn.title = `${item.label} · ${item.sub}`;
      el('span', QUICK_KIND_LABELS[item.kind] || '', btn, `quick-chip-tag quick-tag-${item.kind}`);
      el('span', item.label, btn, 'quick-chip-label');
      if (removable) {
        const rm = action(wrap, '×', event => {
          event.stopPropagation();
          removeFavorite(item.kind, item.id);
        }, 'quick-chip-remove');
        rm.setAttribute('aria-label', `取消收藏 ${item.label}`);
        rm.title = `取消收藏 ${item.label}`;
      }
      return wrap;
    }

    function renderStrip() {
      const strip = document.querySelector('#quick-access-strip');
      if (!strip) return;
      const favKeys = new Set(favorites.map(quickItemKey));
      const visibleRecent = recent.filter(item => !favKeys.has(quickItemKey(item))).slice(0, 6);
      strip.replaceChildren();
      if (!favorites.length && !visibleRecent.length) {
        strip.hidden = true;
        return;
      }
      strip.hidden = false;
      if (favorites.length) {
        const block = el('div', null, strip, 'quick-access-block');
        const head = el('div', null, block, 'quick-access-head');
        el('span', `收藏（${favorites.length}）`, head, 'quick-access-title');
        const list = el('div', null, block, 'quick-access-list');
        for (const item of favorites.slice(0, 12)) {
          list.append(createChip(item, true));
        }
      }
      if (visibleRecent.length) {
        const block = el('div', null, strip, 'quick-access-block');
        const head = el('div', null, block, 'quick-access-head');
        el('span', '最近查看', head, 'quick-access-title');
        const clearBtn = action(head, '清空', clearRecent, 'quick-clear-btn');
        clearBtn.title = '清空最近查看记录';
        const list = el('div', null, block, 'quick-access-list');
        for (const item of visibleRecent) {
          list.append(createChip(item, false));
        }
      }
    }

    function createFavoriteButton(rawEntity) {
      const entity = normalizeQuickItem(rawEntity);
      if (!entity) return null;
      const button = action(null, '', () => toggleFavorite(entity, true), 'fav-toggle');
      button.dataset.favKind = entity.kind;
      button.dataset.favId = entity.id;
      syncFavButton(button, entity);
      favButtons.add({button, entity});
      return button;
    }

    function isEditableTarget(target) {
      if (!(target instanceof Element)) return false;
      if (target.isContentEditable) return true;
      return Boolean(target.closest(
        'input:not([type="range"]):not([type="checkbox"]):not([type="radio"]):not([type="button"]):not([type="submit"]), textarea, select, [role="textbox"]'
      ));
    }

    function handleKeydown(event) {
      const inDialog = Boolean(document.querySelector('dialog[open]'));
      const queryEl = document.querySelector('#query');
      const sidebarEl = document.querySelector('#sidebar');
      const resolved = resolveShortcutAction(event, {
        inDialog,
        inEditable: isEditableTarget(event.target),
        pickingSpot: (typeof railSpotter !== 'undefined' && Boolean(railSpotter.picking))
          || (typeof stationPairPicker !== 'undefined' && Boolean(stationPairPicker.picking)),
        theaterMode: typeof theaterMode !== 'undefined' && Boolean(theaterMode.active),
        panelWindow: sidebarEl?.dataset.window || 'closed',
        queryFocused: Boolean(queryEl && document.activeElement === queryEl)
      });
      if (!resolved) return;

      event.preventDefault();
      switch (resolved.action) {
        case 'focus-search':
          if (typeof setPanelWindow === 'function') setPanelWindow('search');
          if (typeof stationPairPicker !== 'undefined') stationPairPicker.setSearchMode('single', false);
          renderStrip();
          if (queryEl) {
            queryEl.focus({preventScroll: true});
            queryEl.select();
          }
          break;
        case 'blur-search':
          queryEl?.blur();
          break;
        case 'close-panel':
          if (typeof setPanelWindow === 'function') setPanelWindow('closed');
          break;
        case 'jump-live': {
          const liveBtn = document.querySelector('#live-now');
          if (liveBtn) liveBtn.click();
          showToast('已切回当前北京时间 (LIVE)');
          break;
        }
        case 'toggle-theme': {
          const themeBtn = document.querySelector('#theme-toggle');
          if (themeBtn) themeBtn.click();
          const dark = document.documentElement.dataset.theme === 'dark';
          showToast(dark ? '已切换深色主题' : '已切换浅色主题');
          break;
        }
        case 'toggle-trains': {
          const trainSwitch = document.querySelector('#map-show-trains');
          if (trainSwitch) {
            trainSwitch.checked = !trainSwitch.checked;
            trainSwitch.onchange?.();
            showToast(trainSwitch.checked ? '已显示地图列车' : '已隐藏列车（按 H 恢复）');
          }
          break;
        }
        case 'toggle-construction': {
          if (typeof constructionRail !== 'undefined') {
            const on = constructionRail.toggle(true);
            showToast(on ? '已开启在建铁路（虚线）' : '已关闭在建铁路图层');
          }
          break;
        }
        case 'toggle-clock': {
          const liveToggle = document.querySelector('#live-toggle');
          if (liveToggle) liveToggle.click();
          break;
        }
        case 'toggle-theater': {
          if (typeof theaterMode !== 'undefined') {
            const on = theaterMode.toggle();
            if (!on) showToast('已退出全屏观车模式');
          }
          break;
        }
        case 'exit-theater': {
          if (typeof theaterMode !== 'undefined') {
            theaterMode.setActive(false);
            showToast('已退出全屏观车模式');
          }
          break;
        }
        case 'step-time': {
          if (typeof liveTimeline !== 'undefined') {
            const nextMs = liveTimeline.time() + resolved.deltaSec * 1000;
            liveTimeline.jump(nextMs);
            const clockTxt = liveTimeline.iso(nextMs).slice(11, 16);
            const mins = Math.round(resolved.deltaSec / 60);
            showToast(`时间轴 ${mins > 0 ? `+${mins}` : mins} 分钟 · ${clockTxt}`);
          }
          break;
        }
        case 'toggle-help': {
          const aboutToggleEl = document.querySelector('#about-toggle');
          const wasAbout = sidebarEl?.dataset.window === 'about';
          if (aboutToggleEl) aboutToggleEl.click();
          if (!wasAbout) {
            requestAnimationFrame(() => {
              document.querySelector('#about-shortcuts')?.scrollIntoView({block: 'start', behavior: 'smooth'});
            });
          }
          break;
        }
      }
    }

    function install() {
      favorites = loadList(QUICK_FAV_KEY, QUICK_FAV_MAX);
      recent = loadList(QUICK_RECENT_KEY, QUICK_RECENT_MAX);
      renderStrip();
      if (!installed) {
        installed = true;
        document.addEventListener('keydown', handleKeydown);
      }
    }

    return {
      install,
      isFavorite,
      toggleFavorite,
      removeFavorite,
      recordRecent,
      clearRecent,
      renderStrip,
      createFavoriteButton,
      showToast,
      get favorites() { return favorites.map(x => ({...x})); },
      get recent() { return recent.map(x => ({...x})); }
    };
  })();
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    QUICK_FAV_KEY,
    QUICK_RECENT_KEY,
    QUICK_FAV_MAX,
    QUICK_RECENT_MAX,
    normalizeQuickItem,
    quickItemKey,
    toggleFavoriteList,
    recordRecentList,
    resolveShortcutAction
  };
}
