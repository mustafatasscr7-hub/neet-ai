// Shared dark/light theme engine for NEET-AI. Include on every page:
// <script src="./theme.js"></script>
// Persists to the same 'theme' localStorage key chat.html's Settings panel already uses.
// Applies 'light-mode' on <body> so each page's own `body.light-mode { ... }` CSS takes over.

const THEME_KEY = 'theme';

function getTheme() {
  return localStorage.getItem(THEME_KEY) || 'dark';
}

function setTheme(theme) {
  localStorage.setItem(THEME_KEY, theme);
  applyThemeClass();
  document.dispatchEvent(new CustomEvent('themechange', { detail: { theme } }));
}

function toggleTheme() {
  setTheme(getTheme() === 'light' ? 'dark' : 'light');
}

function applyThemeClass() {
  const isLight = getTheme() === 'light';
  document.body.classList.toggle('light-mode', isLight);
  document.body.classList.toggle('dark-mode', !isLight);
}

document.addEventListener('DOMContentLoaded', applyThemeClass);

// Staging marker: a small label so a staging page is never mistaken for production. Shown only
// when this page is actually served from a staging host -- never touches production (no main
// branch copy of this check even runs there differently, but the hostname guard means it would
// still show nothing even if it did).
function addStagingBadge() {
  const host = location.hostname;
  if (!host.startsWith('dev.') && !host.includes('staging')) return;
  const badge = document.createElement('div');
  badge.textContent = 'STAGING';
  badge.setAttribute('aria-hidden', 'true');
  Object.assign(badge.style, {
    position: 'fixed',
    top: '0',
    left: '50%',
    transform: 'translateX(-50%)',
    zIndex: '999999',
    background: '#1d4ed8',
    color: '#ffffff',
    fontFamily: 'system-ui, -apple-system, sans-serif',
    fontSize: '11px',
    fontWeight: '600',
    letterSpacing: '0.05em',
    padding: '2px 10px',
    borderRadius: '0 0 6px 6px',
    pointerEvents: 'none',
  });
  document.body.appendChild(badge);
}

document.addEventListener('DOMContentLoaded', addStagingBadge);
