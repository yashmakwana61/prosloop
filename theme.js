(() => {
  const storageKey = 'prosloop-appearance';
  const choices = ['system', 'light', 'dark'];
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  let saved;
  try { saved = localStorage.getItem(storageKey); } catch { /* Storage can be disabled. */ }
  const url = new URL(location.href);
  const preview = url.searchParams.get('theme');
  let preference = choices.includes(preview) ? preview : choices.includes(saved) ? saved : 'system';

  function applyTheme() {
    document.documentElement.dataset.theme = preference === 'system' ? (system.matches ? 'dark' : 'light') : preference;
  }

  applyTheme();
  system.addEventListener('change', applyTheme);

  document.addEventListener('DOMContentLoaded', () => {
    const select = document.getElementById('appearance-theme');
    if (!select) return;
    select.value = preference;
    select.addEventListener('change', () => {
      if (!choices.includes(select.value)) return;
      preference = select.value;
      applyTheme();
      try { localStorage.setItem(storageKey, preference); } catch { /* Apply for this page if storage is disabled. */ }
      const current = new URL(location.href);
      if (current.searchParams.has('theme')) {
        current.searchParams.delete('theme');
        history.replaceState(history.state, '', current);
      }
    });
  });
})();
