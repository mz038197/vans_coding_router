// The settings file (ADR 0121) and what the menu 更多 does. The server reads an uploaded file:
// src/domain/model_document_upload.py. The HTML of the menu is in view.js.
(function (root) {
  const { draft: rules } = root.VansModelSettings;
  const TEMPLATE_FILE = 'router-model-template.json';

  // A download always has `shelves`, so the upload puts each feature back.
  const textOf = (draft) => `${JSON.stringify(rules.toDocument(draft), null, 2)}\n`;

  // The part of a source (see page.js) that the files need. `fileName` is for 下載目前清單.
  function fileRequests({ request, fileName }) {
    return {
      fileName,
      readTemplate: async () => rules.fromDocument(await request('/teacher/router-model-template'), null),
      // Gives the new draft. It stores nothing.
      async upload(draft, uploaded) {
        const body = { current: rules.toDocument(draft), uploaded, classroom_model_choice: draft.mode };
        const document = await request('/teacher/session-chat-language-models/upload', { method: 'POST', body: JSON.stringify(body) });
        return rules.fromDocument(document, draft.mode);
      },
    };
  }

  // Puts the file in the draft of the editor. When it throws, the draft did not change.
  async function load(editor, source, file) {
    const text = await file.text().catch(() => { throw new Error('讀不到這個檔案'); });
    let uploaded;
    try {
      uploaded = JSON.parse(text);
    } catch {
      throw new Error('這個檔案不是 JSON 檔');
    }
    let sent;
    let next;
    // The teacher can change the draft during the request. The file then goes on the changed draft.
    do {
      sent = editor.state.draft;
      next = await source.upload(sent, uploaded);
    } while (editor.state.draft !== sent);
    editor.change(() => next);
  }

  // Gives the actions of the menu for page.js.
  // `onLoaded` runs when a file is in the draft. `onFailed` gets the message and the error.
  function mountMenu({ host, signal, editor, source, downloadFile, onLoaded, onFailed }) {
    const find = (selector) => host.querySelector(selector);
    const list = () => find('[data-menu]');
    const button = () => find('[data-act="menu"]');

    function setOpen(open) {
      if (!list()) return;
      list().hidden = !open;
      button().setAttribute('aria-expanded', String(open));
    }
    const isOutside = (target) => !target?.closest?.('.ms-menu');
    // The button that had the focus is hidden after this.
    function close() {
      setOpen(false);
      button().focus();
    }

    document.addEventListener('click', (event) => { if (isOutside(event.target)) setOpen(false); }, { signal });
    host.addEventListener('focusout', (event) => { if (event.relatedTarget && isOutside(event.relatedTarget)) setOpen(false); }, { signal });
    host.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !isOutside(event.target) && !list().hidden) close();
    }, { signal });
    host.addEventListener('change', async (event) => {
      const [file] = (event.target.matches('[data-settings-file]') && event.target.files) || [];
      if (!file) return;
      try {
        const loading = load(editor, source, file);
        // The same file can be chosen again.
        event.target.value = '';
        await loading;
        if (!signal.aborted) onLoaded();
      } catch (err) {
        if (!signal.aborted) onFailed('file-refused', err);
      }
    }, { signal });

    return {
      menu: () => setOpen(list().hidden),
      upload() {
        close();
        find('[data-settings-file]').click();
      },
      async 'download-template'() {
        close();
        try {
          downloadFile(TEMPLATE_FILE, textOf(await source.readTemplate()));
        } catch (err) {
          if (!signal.aborted) onFailed('template-unread', err);
        }
      },
      'download-current'() {
        close();
        downloadFile(source.fileName, textOf(editor.state.draft));
      },
      ids() {
        const shown = host.classList.toggle('shows-ids');
        find('[data-act="ids"]').textContent = shown ? '隱藏模型 ID' : '顯示模型 ID';
        close();
      },
    };
  }

  root.VansModelSettings.settingsFile = { textOf, fileRequests, load, mountMenu };
})(window);
