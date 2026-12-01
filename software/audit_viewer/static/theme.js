(() => {
  const KEY = 'sc-theme';
  let t = null;
  try { t = localStorage.getItem(KEY); } catch (_) { /* storage can be blocked */ }
  if (t !== 'light' && t !== 'dark') t = 'dark';
  document.documentElement.dataset.theme = t;
  document.addEventListener('DOMContentLoaded', () => {
    const b = document.getElementById('theme');
    if (!b) return;
    const paint = () => {
      const cur = document.documentElement.dataset.theme;
      b.textContent = cur === 'dark' ? '☀' : '☾';
      b.setAttribute('aria-label', cur === 'dark' ? 'Switch to light mode' : 'Switch to dark mode');
      b.title = b.getAttribute('aria-label');
    };
    b.addEventListener('click', () => {
      const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem(KEY, next); } catch (_) { /* ignore */ }
      paint();
    });
    paint();
  });
})();
