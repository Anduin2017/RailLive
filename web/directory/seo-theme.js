'use strict';

(function () {
  try {
    const pref = localStorage.getItem('rails.theme');
    if (pref === 'dark' || pref === 'light') {
      document.documentElement.dataset.theme = pref;
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute('content', pref === 'dark' ? '#0d131a' : '#236553');
    }
  } catch {
    // Storage may be unavailable under privacy restrictions; fall back to CSS media query.
  }
})();
