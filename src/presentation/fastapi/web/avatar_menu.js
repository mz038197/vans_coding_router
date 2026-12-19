// The avatar menu at the right of the top bar (ADR 0116). The Portal and the lobby host share it.
//
//   const menu = VansAvatarMenu.mount(host, { onLogout, onOpen, getTheme, applyTheme });
//   menu.show(me);   // `me` is the answer of /auth/me
//   menu.clear();    // removes the person from the page
(function () {
  const PANEL_ID = 'avatarMenuPanel';
  const ROLES = [['admin', '管理員'], ['teacher', '老師'], ['student', '學生']];
  const THEMES = [['light', '淺色'], ['dark', '深色']];

  function node(tag, className, text) {
    const made = document.createElement(tag);
    if (className) made.className = className;
    if (text) made.textContent = text;
    if (tag === 'button') made.type = 'button';
    return made;
  }

  function avatarButton(me) {
    const button = node('button', 'avatar-button');
    button.setAttribute('aria-label', `帳號選單：${me.name}`);
    button.setAttribute('aria-controls', PANEL_ID);
    button.append(node('span', '', ([...String(me.name || '').trim()][0] || '?').toUpperCase()));
    if (me.picture_url) {
      // The letter stays until the photo loads, and for good when it does not.
      const photo = node('img');
      photo.alt = '';
      photo.hidden = true;
      photo.referrerPolicy = 'no-referrer';
      photo.addEventListener('load', () => { photo.hidden = false; });
      photo.addEventListener('error', () => photo.remove());
      photo.src = me.picture_url;
      button.append(photo);
    }
    return button;
  }

  function identity(me) {
    const box = node('div', 'avatar-menu-identity');
    box.append(node('div', 'avatar-menu-name', me.name));
    // A nickname student's email is made up by the router; show only the Classroom Nickname.
    if (me.email && !String(me.email).endsWith('@nickname.invalid')) {
      box.append(node('div', 'avatar-menu-email', me.email));
    }
    const tags = node('div', 'tag-row');
    const roles = me.roles || [me.role];
    tags.append(...ROLES.filter(([role]) => roles.includes(role))
      .map(([role, label]) => node('span', `tag tag-role-${role}`, label)));
    box.append(tags);
    return box;
  }

  function mount(host, { onLogout, onOpen, getTheme, applyTheme }) {
    let button = null;
    let panel = null;
    let themeButtons = [];

    function paintTheme() {
      const current = getTheme();
      themeButtons.forEach(([theme, choice]) => choice.setAttribute('aria-pressed', String(theme === current)));
    }

    function setOpen(open) {
      if (!panel) return;
      panel.hidden = !open;
      button.setAttribute('aria-expanded', String(open));
      if (open) {
        paintTheme();
        onOpen?.();
      }
    }

    function themeRow() {
      const row = node('div', 'avatar-menu-theme');
      const group = node('div', 'avatar-menu-theme-choices');
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', '外觀');
      themeButtons = THEMES.map(([theme, label]) => {
        const choice = node('button', '', label);
        choice.addEventListener('click', () => { applyTheme(theme); paintTheme(); });
        return [theme, choice];
      });
      group.append(...themeButtons.map(([, choice]) => choice));
      row.append(node('span', '', '外觀'), group);
      return row;
    }

    function show(me) {
      button = avatarButton(me);
      button.addEventListener('click', () => setOpen(panel.hidden));
      const logout = node('button', 'avatar-menu-item', '登出');
      logout.addEventListener('click', () => onLogout());
      panel = node('div', 'avatar-menu-panel');
      panel.id = PANEL_ID;
      panel.append(identity(me), themeRow(), logout);
      host.replaceChildren(button, panel);
      setOpen(false);
    }

    function clear() {
      button = panel = null;
      themeButtons = [];
      host.replaceChildren();
    }

    // Not `click`: iOS Safari sends none for a tap on plain page content.
    document.addEventListener('pointerdown', (event) => {
      if (!host.contains(event.target)) setOpen(false);
    });
    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || !panel || panel.hidden) return;
      setOpen(false);
      button.focus();
    });
    host.addEventListener('focusout', (event) => {
      if (event.relatedTarget && !host.contains(event.relatedTarget)) setOpen(false);
    });

    return { show, clear };
  }

  window.VansAvatarMenu = { mount };
})();
