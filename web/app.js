/* Локальный DeepSeek — клиентская логика */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  config: null,
  chats: [],
  chat: null,
  messages: [],
  streaming: false,
  abort: null,
  pending: null,
  prompts: [],
  promptQuery: '',
  editingPrompt: null,
  emptyHtml: '',
  folders: [],
  liveModels: null,
  chatFilter: 'active',
  folderFilter: '',
  usage: null,
  health: null,
  attachments: [],
  uploading: 0,
};

const ALLOWED_IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
const DEFAULT_UPLOAD_MAX = 8 * 1024 * 1024;
const DEFAULT_UPLOAD_COUNT = 4;

const EFFORT_LABELS = { low: 'low', high: 'high', max: 'max' };

/* ------------------------------------------------------------------ утилиты */

function toast(text, ms = 2600) {
  const el = $('#toast');
  el.textContent = text;
  el.classList.remove('hidden');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => el.classList.add('hidden'), ms);
}

function fmtMoney(value) {
  const num = Number(value) || 0;
  if (num === 0) return '$0';
  if (num < 0.0001) return '$' + num.toFixed(6);
  if (num < 1) return '$' + num.toFixed(4);
  return '$' + num.toFixed(2);
}

function fmtTokens(value) {
  const num = Number(value) || 0;
  if (num >= 1_000_000) return (num / 1_000_000).toFixed(2) + 'M';
  if (num >= 1000) return (num / 1000).toFixed(1) + 'k';
  return String(num);
}

function debounce(fn, ms = 250) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

async function api(path, options = {}) {
  const init = { method: options.method || 'GET', headers: {} };
  if (options.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  const res = await fetch(path, init);
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      message = data.detail || data.message || message;
    } catch (err) { /* не JSON — оставляем как есть */ }
    throw new Error(message);
  }
  return res.json();
}

/* -------------------------------------------------------------- вложения */

function attachmentUrl(item) {
  return '/api/uploads/' + encodeURIComponent(item.id);
}

function uploadLimits() {
  const limits = (state.config && state.config.limits) || {};
  return {
    maxBytes: Number(limits.upload_max_bytes) || DEFAULT_UPLOAD_MAX,
    maxCount: Number(limits.upload_max_per_message) || DEFAULT_UPLOAD_COUNT,
  };
}

function attachmentPayload() {
  return state.attachments.map((item) => ({
    id: item.id,
    name: item.name,
    mime: item.mime,
    size: item.size,
  }));
}

function clearAttachments() {
  state.attachments = [];
  renderAttachmentPreviews();
}

function renderAttachmentPreviews() {
  const box = $('#attachment-previews');
  if (!box) return;
  box.innerHTML = '';
  box.classList.toggle('hidden', !state.attachments.length);
  for (const item of state.attachments) {
    const card = el('div', 'attachment-preview');
    const img = document.createElement('img');
    img.src = attachmentUrl(item);
    img.alt = item.name || 'картинка';
    img.loading = 'lazy';
    const name = el('span', 'attachment-name', item.name || 'картинка');
    name.title = item.name || '';
    const remove = actionButton('✕', 'Убрать картинку', () => {
      state.attachments = state.attachments.filter((current) => current.id !== item.id);
      renderAttachmentPreviews();
      syncToolAvailability();
    });
    remove.className = 'attachment-remove';
    card.append(img, name, remove);
    box.append(card);
  }
}

function fileToDataURL(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('Не удалось прочитать файл'));
    reader.readAsDataURL(file);
  });
}

async function addFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  if (state.streaming) return toast('Сначала остановите ответ');
  if (!state.chat) {
    try {
      await newChat();
    } catch (err) {
      toast('Не удалось создать чат: ' + err.message);
      return;
    }
  }
  if (!state.chat) return;
  if (!modelCaps(state.chat.model).vision) {
    return toast('Модель ' + state.chat.model + ' не поддерживает картинки');
  }
  const limits = uploadLimits();
  const room = limits.maxCount - state.attachments.length;
  if (room <= 0) return toast('Можно прикрепить не больше ' + limits.maxCount + ' картинок');
  const accepted = [];
  for (const file of files) {
    if (!ALLOWED_IMAGE_TYPES.includes(file.type)) {
      toast('Пропущен файл ' + file.name + ': только PNG, JPEG, GIF или WebP');
      continue;
    }
    if (file.size > limits.maxBytes) {
      toast('Файл ' + file.name + ' больше ' + Math.round(limits.maxBytes / 1048576) + ' МБ');
      continue;
    }
    accepted.push(file);
  }
  if (accepted.length > room) toast('Прикреплены только первые ' + room + ' картинок');
  for (const file of accepted.slice(0, room)) {
    state.uploading += 1;
    syncToolAvailability();
    updateStatusLine('Загрузка картинки «' + file.name + '»…');
    try {
      const dataUrl = await fileToDataURL(file);
      const meta = await api('/api/uploads', {
        method: 'POST',
        body: { data: dataUrl, name: file.name },
      });
      state.attachments.push(meta);
      renderAttachmentPreviews();
    } catch (err) {
      toast('Не удалось загрузить ' + file.name + ': ' + err.message, 5000);
    } finally {
      state.uploading -= 1;
      syncToolAvailability();
      if (!state.uploading) updateStatusLine();
    }
  }
}

function galleryNode(items) {
  const gallery = el('div', 'attachment-gallery');
  for (const item of items || []) {
    if (!item || !item.id) continue;
    const link = el('a', 'attachment-thumb');
    link.href = attachmentUrl(item);
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.title = item.name || 'картинка';
    const img = document.createElement('img');
    img.src = attachmentUrl(item);
    img.alt = item.name || 'картинка';
    img.loading = 'lazy';
    link.append(img);
    gallery.append(link);
  }
  return gallery;
}

/* ----------------------------------------------------------- модели/тема */

function modelCaps(model) {
  const map = (state.config && state.config.model_capabilities) || {};
  return map[model] || { tools: false, title: false, vision: false };
}

function applyTheme(theme) {
  const value = theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = value;
  try { localStorage.setItem('ds-theme', value); } catch (err) { /* ignore */ }
}

function fillModelSelect(select, selected) {
  if (!select) return;
  const models = (state.config && state.config.models) || [];
  select.innerHTML = '';
  for (const model of models) {
    const option = el('option', '', model);
    option.value = model;
    select.append(option);
  }
  if (selected && models.includes(selected)) select.value = selected;
}

function numberOrNull(value) {
  const text = String(value ?? '').trim().replace(',', '.');
  if (!text) return null;
  const num = Number(text);
  return Number.isFinite(num) ? num : null;
}

async function loadFolders() {
  try {
    const data = await api('/api/folders');
    state.folders = data.folders || [];
    renderFolderFilter();
  } catch (err) { /* папки вторичны */ }
}

function renderFolderFilter() {
  const select = $('#folder-filter');
  if (!select) return;
  const current = select.value;
  select.innerHTML = '';
  const all = el('option', '', 'Все папки');
  all.value = '';
  select.append(all);
  const none = el('option', '', 'Без папки');
  none.value = 'none';
  select.append(none);
  for (const folder of state.folders) {
    const option = el('option', '', folder.name + ' (' + folder.chats + ')');
    option.value = String(folder.id);
    select.append(option);
  }
  if (Array.from(select.options).some((option) => option.value === current)) select.value = current;
  else if (state.folderFilter) select.value = state.folderFilter;
}

/* ----------------------------------------------------------------- markdown */

if (window.marked) {
  marked.setOptions({ gfm: true, breaks: true });
}

function renderMarkdown(text) {
  const source = text || '';
  if (!window.marked || !window.DOMPurify) {
    return '<p>' + source.replace(/[&<>]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[ch]) + '</p>';
  }
  return DOMPurify.sanitize(marked.parse(source), { ADD_ATTR: ['target', 'rel'] });
}

const KATEX_OPTIONS = {
  throwOnError: false,
  delimiters: [
    { left: '$$', right: '$$', display: true },
    { left: '\\[', right: '\\]', display: true },
    { left: '$', right: '$', display: false },
    { left: '\\(', right: '\\)', display: false },
  ],
};

function enhanceContent(el, withMath = true) {
  el.querySelectorAll('pre code').forEach((code) => {
    if (window.hljs && !code.dataset.highlighted) {
      try { hljs.highlightElement(code); } catch (err) { /* ignore */ }
    }
    const pre = code.parentElement;
    if (!pre.querySelector('.copy-code')) {
      const btn = document.createElement('button');
      btn.className = 'copy-code';
      btn.type = 'button';
      btn.textContent = 'копировать';
      btn.addEventListener('click', () => {
        const text = code.innerText;
        navigator.clipboard.writeText(text).then(() => toast('Код скопирован'));
      });
      pre.appendChild(btn);
    }
  });
  if (withMath && window.renderMathInElement) {
    try { renderMathInElement(el, KATEX_OPTIONS); } catch (err) { /* ignore */ }
  }
}

/* ------------------------------------------------------- разбор tool-событий */

function describeStep(event) {
  if (!event || typeof event !== 'object') return String(event || 'шаг');
  const call = event.call || event.data || event;
  const kind = call.kind || call.name || call.tool || event.type || 'шаг';
  const action = call.action || call.event || '';
  const query = call.query || call.q || '';
  const url = call.url || call.href || '';
  const status = call.status || '';
  let text = [kind, action].filter(Boolean).join(': ');
  if (query) text += ` «${query}»`;
  else if (url) text += ` ${url}`;
  if (status) text += ` · ${status}`;
  if (!text.trim()) {
    try { return JSON.stringify(event).slice(0, 200); } catch (err) { return 'шаг'; }
  }
  return text;
}

function collectCitations(annotations) {
  const seen = new Set();
  const result = [];
  const push = (url, title) => {
    if (!url || seen.has(url)) return;
    seen.add(url);
    result.push({ url, title: title || url });
  };
  for (const item of annotations || []) {
    if (!item || typeof item !== 'object') continue;
    const citation = item.url_citation || item.source || item;
    push(citation.url || item.url, citation.title || item.title || citation.name);
  }
  return result;
}

/* -------------------------------------------------- отрисовка сообщений */

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function actionButton(label, title, onClick) {
  const btn = el('button', '', label);
  btn.type = 'button';
  if (title) btn.title = title;
  btn.addEventListener('click', onClick);
  return btn;
}

function nearBottom() {
  const box = $('#messages');
  return box.scrollHeight - box.scrollTop - box.clientHeight < 140;
}

function scrollBottom(force = false) {
  const box = $('#messages');
  if (force || nearBottom()) box.scrollTop = box.scrollHeight;
}

function userNode(msg) {
  const wrap = el('div', 'msg user');
  const column = el('div', 'msg-col');
  if (Array.isArray(msg.attachments) && msg.attachments.length) {
    column.append(galleryNode(msg.attachments));
  }
  if ((msg.content || '').trim()) {
    column.append(el('div', 'bubble', msg.content));
  }
  const actions = el('div', 'msg-actions');
  actions.append(
    actionButton('изменить', 'Отредактировать и отправить заново', () => startEdit(msg)),
    actionButton('удалить', 'Удалить сообщение и всё после него', () => deleteMessage(msg)),
  );
  column.append(actions);
  column.style.display = 'flex';
  column.style.flexDirection = 'column';
  column.style.alignItems = 'flex-end';
  wrap.append(column);
  return wrap;
}

function usageLine(msg) {
  const parts = [];
  if (msg.prompt_tokens) parts.push('↑ ' + fmtTokens(msg.prompt_tokens));
  if (msg.cache_hit_tokens) parts.push('кэш ' + fmtTokens(msg.cache_hit_tokens));
  if (msg.completion_tokens) parts.push('↓ ' + fmtTokens(msg.completion_tokens));
  if (msg.cost_usd) parts.push(fmtMoney(msg.cost_usd));
  return parts.join(' · ');
}

function assistantNode(msg, options = {}) {
  const wrap = el('div', 'msg assistant');
  const head = el('div', 'msg-head');
  const model = msg.model || (state.chat && state.chat.model) || 'deepseek';
  head.append(el('div', 'avatar', '🐋'), el('span', '', model));
  if (msg.status === 'aborted') head.append(el('span', '', '· остановлено'));
  if (msg.status === 'error') head.append(el('span', '', '· ошибка'));
  wrap.append(head);

  if (Array.isArray(msg.events) && msg.events.length) {
    const steps = el('div', 'steps');
    for (const event of msg.events) {
      const item = el('div', 'step-item');
      item.append(el('span', 'step-dot', '•'), document.createTextNode(describeStep(event)));
      steps.append(item);
    }
    wrap.append(steps);
  }

  if (msg.reasoning) {
    const details = el('details', 'reasoning');
    if (options.openReasoning) details.open = true;
    const body = el('div', 'reasoning-body', msg.reasoning);
    details.append(el('summary', '', 'Размышление (' + fmtTokens(msg.reasoning.length) + ' симв.)'), body);
    wrap.append(details);
  }

  const content = el('div', 'content');
  if (msg.status === 'error' && !(msg.content || '').trim()) {
    content.append(el('div', 'error-box', msg.error_text || 'Не удалось получить ответ. Проверьте ключ в .env и соединение.'));
  } else {
    content.innerHTML = renderMarkdown(msg.content);
    wrap.append(content);
    if (msg.content) enhanceContent(content, true);
  }

  const citations = collectCitations(msg.annotations);
  if (citations.length) {
    const box = el('div', 'citations');
    citations.forEach((item) => {
      const link = el('a', '', item.title);
      link.href = item.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      box.append(link);
    });
    wrap.append(box);
  }

  const foot = el('div', 'msg-foot');
  const line = usageLine(msg);
  if (line) foot.append(el('span', '', line));
  const actions = el('div', 'msg-actions');
  actions.append(actionButton('копировать', 'Скопировать ответ', () => copyText(msg.content)));
  if (options.isLast) {
    actions.append(actionButton('перегенерировать', 'Получить другой ответ', () => regenerate()));
  }
  actions.append(actionButton('удалить', 'Удалить сообщение', () => deleteMessage(msg)));
  foot.append(actions);
  wrap.append(foot);
  return wrap;
}

function findLastAssistantId() {
  for (let i = state.messages.length - 1; i >= 0; i -= 1) {
    if (state.messages[i].role === 'assistant') return state.messages[i].id;
  }
  return null;
}

function renderMessages() {
  const box = $('#messages');
  const stick = nearBottom();
  box.innerHTML = '';
  if (!state.messages.length && !state.pending) {
    box.innerHTML = state.emptyHtml;
    return;
  }
  const lastAssistantId = findLastAssistantId();
  for (const msg of state.messages) {
    if (msg.role === 'user') box.append(userNode(msg));
    else if (msg.role === 'assistant') {
      box.append(assistantNode(msg, { isLast: msg.id === lastAssistantId }));
    }
  }
  if (state.pending && state.pending.wrap) box.append(state.pending.wrap);
  if (stick) scrollBottom(true);
}

/* --------------------------------------------------- узел текущего ответа */

function createPendingNode() {
  const wrap = el('div', 'msg assistant');
  const head = el('div', 'msg-head');
  const statusEl = el('span', '', 'думает…');
  const model = (state.chat && state.chat.model) || 'deepseek';
  head.append(el('div', 'avatar', '🐋'), el('span', '', model), statusEl);

  const stepsEl = el('div', 'steps');
  const reasoning = el('details', 'reasoning hidden');
  const reasoningBody = el('div', 'reasoning-body');
  reasoning.append(el('summary', '', 'Размышление'), reasoningBody);
  const contentEl = el('div', 'content cursor');
  const citationsEl = el('div', 'citations');
  const foot = el('div', 'msg-foot');
  foot.append(el('span', '', ''));

  wrap.append(head, stepsEl, reasoning, contentEl, citationsEl, foot);
  scrollBottom(true);

  return {
    wrap,
    statusEl,
    stepsEl,
    reasoning,
    reasoningBody,
    contentEl,
    citationsEl,
    content: '',
    reasoningText: '',
    steps: [],
    annotations: [],
    error: null,
    done: false,
    frame: null,
  };
}

function renderPending(incremental = true) {
  const p = state.pending;
  if (!p) return;
  if (p.reasoningText) {
    p.reasoning.classList.remove('hidden');
    p.reasoningBody.textContent = p.reasoningText;
    if (incremental) p.reasoning.open = true;
  }
  p.stepsEl.innerHTML = '';
  for (const event of p.steps) {
    const item = el('div', 'step-item');
    item.append(el('span', 'step-dot', '•'), document.createTextNode(describeStep(event)));
    p.stepsEl.append(item);
  }
  p.contentEl.classList.toggle('cursor', !p.done);
  p.contentEl.innerHTML = renderMarkdown(p.content);
  enhanceContent(p.contentEl, p.done);
  if (p.annotations && p.annotations.length) {
    p.citationsEl.innerHTML = '';
    collectCitations(p.annotations).forEach((item) => {
      const link = el('a', '', item.title);
      link.href = item.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      p.citationsEl.append(link);
    });
  }
  scrollBottom();
}

function schedulePendingRender() {
  const p = state.pending;
  if (!p || p.frame) return;
  p.frame = setTimeout(() => {
    p.frame = null;
    renderPending(true);
  }, 90);
}

/* ------------------------------------------------------ вспомогательные UI */

function copyText(text) {
  navigator.clipboard.writeText(text || '')
    .then(() => toast('Скопировано'))
    .catch(() => toast('Не удалось скопировать'));
}

function setBusy(busy) {
  state.streaming = busy;
  $('#send').classList.toggle('hidden', busy);
  $('#stop').classList.toggle('hidden', !busy);
  syncToolAvailability();
}

function syncToolAvailability() {
  const chat = state.chat;
  const caps = modelCaps(chat && chat.model);
  const busy = state.streaming;
  const noKey = !!(state.config && state.config.has_key === false);
  $('#model-select').disabled = busy;
  $('#toggle-thinking').disabled = busy || !chat || noKey;
  $('#effort-select').disabled = busy || !chat || !chat.thinking;
  $('#toggle-search').disabled = busy || !chat || !caps.tools || noKey;
  $('#toggle-read-url').disabled = busy || !chat || !caps.tools || noKey;
  $('#open-chat-settings').disabled = !chat;
  $('#export-chat').disabled = !chat;
  const uploading = state.uploading > 0;
  $('#attach-btn').disabled = busy || uploading || noKey || !!(chat && !caps.vision);
  $('#attachment-input').disabled = busy || uploading || noKey;
  $('#send').disabled = uploading;
  $('#composer').classList.toggle('uploading', uploading);
}

function autosize() {
  const input = $('#input');
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 220) + 'px';
}

function updateStatusLine(custom) {
  const line = $('#status-line');
  if (custom) { line.textContent = custom; return; }
  if (!state.chat) { line.textContent = ''; return; }
  const chat = state.chat;
  const bits = [chat.model];
  bits.push(chat.thinking ? 'DeepThink: ' + (chat.reasoning_effort || 'high') : 'DeepThink: выкл');
  if (chat.web_search) bits.push('поиск');
  if (chat.read_url) bits.push('чтение ссылок');
  if (chat.max_tokens) bits.push('max ' + chat.max_tokens);
  if (chat.temperature != null) bits.push('t=' + chat.temperature);
  if (chat.top_p != null) bits.push('top_p=' + chat.top_p);
  if (!modelCaps(chat.model).tools && (chat.web_search || chat.read_url)) {
    bits.push('инструменты недоступны модели');
  }
  line.textContent = bits.join(' · ');
}

/* ------------------------------------------------------------- список чатов */

function groupLabel(iso) {
  const date = new Date(iso);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const diff = Math.round((today - day) / 86400000);
  if (diff <= 0) return 'Сегодня';
  if (diff === 1) return 'Вчера';
  if (diff < 7) return 'На этой неделе';
  if (diff < 30) return 'В этом месяце';
  return 'Раньше';
}

function renderChatList() {
  const box = $('#chat-list');
  box.innerHTML = '';
  if (!state.chats.length) {
    box.append(el('div', 'chat-group-label',
      state.chatFilter === 'archive' ? 'Архив пуст' : 'Пока пусто'));
    return;
  }
  let lastGroup = null;
  for (const chat of state.chats) {
    const group = groupLabel(chat.updated_at);
    if (group !== lastGroup) {
      box.append(el('div', 'chat-group-label', group));
      lastGroup = group;
    }
    const item = el('div', 'chat-item');
    item.setAttribute('role', 'button');
    item.tabIndex = 0;
    if (state.chat && state.chat.id === chat.id) item.classList.add('active');
    const title = el('span', 'chat-title', chat.title || 'Новый чат');
    title.title = chat.title || '';
    item.append(title);
    if (chat.folder_name) item.append(el('span', 'chat-folder-tag', chat.folder_name));

    if (state.chatFilter === 'archive') {
      const restore = el('button', 'chat-pin', '↩');
      restore.type = 'button';
      restore.title = 'Вернуть из архива';
      restore.addEventListener('click', (event) => {
        event.stopPropagation();
        api('/api/chats/' + chat.id, { method: 'PATCH', body: { archived: false } })
          .then(() => { loadChats(); loadFolders(); toast('Чат возвращён из архива'); })
          .catch((err) => toast(err.message));
      });
      item.append(restore);
    } else {
      const pin = el('button', 'chat-pin' + (chat.pinned ? ' pinned' : ''), '📌');
      pin.type = 'button';
      pin.title = chat.pinned ? 'Открепить' : 'Закрепить';
      pin.addEventListener('click', (event) => {
        event.stopPropagation();
        api('/api/chats/' + chat.id, { method: 'PATCH', body: { pinned: !chat.pinned } })
          .then(() => {
            if (state.chat && state.chat.id === chat.id) state.chat.pinned = !chat.pinned;
            loadChats();
          })
          .catch((err) => toast(err.message));
      });
      item.append(pin);
    }

    const del = el('button', 'chat-del', '✕');
    del.type = 'button';
    del.title = 'Удалить чат';
    del.addEventListener('click', (event) => {
      event.stopPropagation();
      removeChat(chat);
    });
    item.append(del);

    item.addEventListener('click', () => openChat(chat.id));
    item.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        openChat(chat.id);
      }
    });
    box.append(item);
  }
}

function chatQuery() {
  const params = new URLSearchParams();
  const search = $('#chat-search').value.trim();
  if (search) params.set('search', search);
  if (state.chatFilter === 'archive') params.set('archived', 'true');
  if (state.folderFilter === 'none') params.set('unfiled', 'true');
  else if (state.folderFilter) params.set('folder_id', state.folderFilter);
  return params.toString();
}

async function loadChats() {
  try {
    const query = chatQuery();
    const data = await api('/api/chats' + (query ? '?' + query : ''));
    state.chats = data.chats;
    renderChatList();
  } catch (err) {
    toast('Не удалось загрузить чаты: ' + err.message);
  }
}

async function removeChat(chat) {
  if (state.streaming) return toast('Сначала остановите ответ');
  if (!confirm('Удалить чат «' + (chat.title || 'Новый чат') + '» без возможности восстановления?')) return;
  try {
    await api('/api/chats/' + chat.id, { method: 'DELETE' });
    if (state.chat && state.chat.id === chat.id) {
      state.chat = null;
      state.messages = [];
      renderMessages();
      syncHeader();
    }
    await loadChats();
    await loadFolders();
    refreshUsage();
  } catch (err) {
    toast(err.message);
  }
}

/* -------------------------------------------------------- чат и шапка */

function syncHeader() {
  const chat = state.chat;
  if (!chat) {
    $('#toggle-thinking').classList.remove('active');
    $('#toggle-search').classList.remove('active');
    $('#toggle-read-url').classList.remove('active');
    updateStatusLine('');
    syncToolAvailability();
    return;
  }
  fillModelSelect($('#model-select'), chat.model);
  $('#toggle-thinking').classList.toggle('active', !!chat.thinking);
  $('#toggle-search').classList.toggle('active', !!chat.web_search);
  $('#toggle-read-url').classList.toggle('active', !!chat.read_url);
  $('#effort-select').value = chat.reasoning_effort || 'high';
  document.title = (chat.title || 'Новый чат') + ' — DeepSeek';
  updateStatusLine();
  updatePromptHint();
  syncToolAvailability();
}

async function patchChat(fields) {
  if (!state.chat) return;
  try {
    state.chat = await api('/api/chats/' + state.chat.id, { method: 'PATCH', body: fields });
    syncHeader();
  } catch (err) {
    toast(err.message);
    syncHeader();
  }
}

async function newChat() {
  const model = state.selectedModel || (state.chat && state.chat.model) || (state.config && state.config.model_default);
  const chat = await api('/api/chats', { method: 'POST', body: { model } });
  state.chat = chat;
  state.messages = [];
  state.pending = null;
  state.editId = null;
  clearAttachments();
  if (state.chatFilter === 'archive') {
    state.chatFilter = 'active';
    $('#chat-view').value = 'active';
  }
  syncHeader();
  renderMessages();
  await loadChats();
  await loadFolders();
  $('#input').focus();
  return chat;
}

async function refreshMessages(chatId) {
  const data = await api('/api/chats/' + chatId);
  state.chat = data.chat;
  state.messages = data.messages;
  syncHeader();
}

async function openChat(chatId) {
  if (state.streaming) return toast('Дождитесь ответа или нажмите «Стоп»');
  try {
    await refreshMessages(chatId);
    state.pending = null;
    state.editId = null;
    clearAttachments();
    renderMessages();
    scrollBottom(true);
    renderChatList();
    if (window.innerWidth <= 900) $('#sidebar').classList.remove('open');
  } catch (err) {
    toast(err.message);
  }
}

/* -------------------------------------------------------------- отправка */

async function readSSE(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index;
    while ((index = buffer.indexOf('\n\n')) >= 0) {
      const chunk = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      for (const line of chunk.split('\n')) {
        if (!line.startsWith('data:')) continue;
        const raw = line.slice(5).trim();
        if (!raw) continue;
        try { onEvent(JSON.parse(raw)); } catch (err) { console.warn('SSE parse error', raw); }
      }
    }
  }
}

function finalizePending(status) {
  const p = state.pending;
  if (!p) return null;
  p.done = true;
  renderPending(false);
  return {
    id: 'local-' + Date.now(),
    role: 'assistant',
    content: p.content,
    reasoning: p.reasoningText || null,
    events: p.steps.length ? p.steps : null,
    annotations: p.annotations.length ? p.annotations : null,
    model: (state.chat && state.chat.model) || null,
    status,
    error_text: p.error,
    prompt_tokens: 0,
    cache_hit_tokens: 0,
    completion_tokens: 0,
    cost_usd: 0,
  };
}

async function runStream(url, body, chatId) {
  const controller = new AbortController();
  state.abort = controller;
  let errorText = null;
  let aborted = false;

  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!response.ok || !response.body) {
      let message = response.status + ' ' + response.statusText;
      try { const data = await response.json(); message = data.detail || message; } catch (err) { /* ignore */ }
      throw new Error(message);
    }
    await readSSE(response, (event) => {
      const p = state.pending;
      if (!p) return;
      if (event.type === 'reasoning') {
        p.reasoningText += event.text;
        schedulePendingRender();
      } else if (event.type === 'content') {
        p.content += event.text;
        schedulePendingRender();
      } else if (event.type === 'step') {
        p.steps.push(event.event);
        schedulePendingRender();
      } else if (event.type === 'annotations') {
        p.annotations = event.items || [];
        schedulePendingRender();
      } else if (event.type === 'title') {
        if (state.chat) state.chat.title = event.title;
        renderChatList();
      } else if (event.type === 'error') {
        errorText = event.message || 'Ошибка запроса';
        p.error = errorText;
        p.done = true;
        renderPending(false);
      } else if (event.type === 'done') {
        if (event.title && state.chat) state.chat.title = event.title;
        if (event.status === 'error') errorText = errorText || 'Ошибка запроса';
      }
    });
  } catch (err) {
    if (err.name === 'AbortError') aborted = true;
    else errorText = err.message;
  }

  const localMessage = finalizePending(errorText ? 'error' : (aborted ? 'aborted' : 'done'));
  state.pending = null;
  state.abort = null;
  setBusy(false);

  try {
    await refreshMessages(chatId);
    const tail = state.messages[state.messages.length - 1];
    const alreadySaved = tail && tail.role === 'assistant' && tail.status === 'error';
    if (errorText && localMessage && !alreadySaved) state.messages.push(localMessage);
    renderMessages();
    scrollBottom(true);
  } catch (err) {
    toast('Не удалось обновить чат: ' + err.message);
    renderMessages();
  }
  await loadChats();
  refreshUsage();
}

async function sendCurrent() {
  const input = $('#input');
  const text = input.value.trim();
  const files = attachmentPayload();
  if (!text && !files.length) return;
  if (state.streaming) return toast('Ответ ещё генерируется');
  if (state.uploading) return toast('Дождитесь загрузки картинок');
  if (!state.chat) await newChat();
  if (!state.chat) return;
  if (files.length && !modelCaps(state.chat.model).vision) {
    return toast('Модель ' + state.chat.model + ' не поддерживает картинки');
  }

  const chatId = state.chat.id;
  const editId = state.editId;
  state.editId = null;
  input.value = '';
  autosize();
  clearAttachments();

  if (editId) {
    state.messages = state.messages.filter((msg) => msg.id <= editId);
    const target = state.messages.find((msg) => msg.id === editId);
    if (target) {
      target.content = text;
      target.attachments = files;
    }
  } else {
    state.messages.push({
      id: 'local-user-' + Date.now(),
      role: 'user',
      content: text,
      attachments: files,
    });
  }

  state.pending = createPendingNode();
  setBusy(true);
  renderMessages();
  scrollBottom(true);

  const url = editId ? '/api/messages/' + editId + '/edit' : '/api/chats/' + chatId + '/messages';
  await runStream(url, { content: text, attachments: files }, chatId);
}

async function regenerate() {
  if (!state.chat || state.streaming) return;
  state.messages = state.messages.filter((msg) => typeof msg.id === 'number');
  state.pending = createPendingNode();
  setBusy(true);
  renderMessages();
  scrollBottom(true);
  await runStream('/api/chats/' + state.chat.id + '/regenerate', {}, state.chat.id);
}

function stopStream() {
  if (state.abort) {
    state.abort.abort();
    toast('Остановлено');
  }
}

function startEdit(msg) {
  if (state.streaming) return toast('Сначала остановите ответ');
  if (typeof msg.id !== 'number') return toast('Сообщение ещё не сохранено');
  state.editId = msg.id;
  state.attachments = (msg.attachments || [])
    .filter((item) => item && item.id)
    .map((item) => ({ ...item }));
  renderAttachmentPreviews();
  if (state.chat && !modelCaps(state.chat.model).vision && state.attachments.length) {
    toast('Текущая модель не поддерживает картинки — выберите vision-модель', 5000);
  }
  const input = $('#input');
  input.value = msg.content || '';
  autosize();
  input.focus();
  updateStatusLine('Редактирование: отправка заменит ответ и удалит продолжение');
}

async function deleteMessage(msg) {
  if (state.streaming) return toast('Сначала остановите ответ');
  if (typeof msg.id !== 'number') {
    state.messages = state.messages.filter((item) => item !== msg);
    renderMessages();
    return;
  }
  if (!confirm('Удалить это сообщение и все следующие за ним?')) return;
  try {
    await api('/api/messages/' + msg.id, { method: 'DELETE' });
    await refreshMessages(state.chat.id);
    renderMessages();
    await loadChats();
    refreshUsage();
  } catch (err) {
    toast(err.message);
  }
}

/* --------------------------------------------------------- библиотека промтов */

async function loadPrompts() {
  try {
    const data = await api('/api/prompts');
    state.prompts = data.prompts || [];
    renderPrompts();
  } catch (err) {
    toast('Не удалось загрузить промты: ' + err.message);
  }
}

function filteredPrompts() {
  const query = state.promptQuery.trim().toLowerCase();
  if (!query) return state.prompts;
  return state.prompts.filter((prompt) => {
    const haystack = [
      prompt.title, prompt.description, prompt.folder, prompt.body,
      (prompt.tags || []).join(' '), (prompt.variables || []).join(' '),
    ].join(' ').toLowerCase();
    return haystack.includes(query);
  });
}

function renderPrompts() {
  const box = $('#prompt-list');
  box.innerHTML = '';
  const items = filteredPrompts();
  if (!items.length) {
    box.append(el('div', 'panel-note', 'Ничего не найдено. Создайте промт или положите .md в папку prompts.'));
    return;
  }
  for (const prompt of items) {
    const card = el('div', 'prompt-card');
    card.append(el('h3', '', prompt.title));
    if (prompt.description) card.append(el('div', 'desc', prompt.description));
    const tags = el('div', 'prompt-tags');
    if (prompt.mode === 'system') tags.append(el('span', 'tag', 'system'));
    if (prompt.folder) tags.append(el('span', 'tag', prompt.folder));
    for (const tag of prompt.tags || []) tags.append(el('span', 'tag', tag));
    if ((prompt.variables || []).length) {
      tags.append(el('span', 'tag', '{{' + prompt.variables.join('}}, {{') + '}}'));
    }
    card.append(tags);

    const actions = el('div', 'prompt-actions');
    actions.append(actionButton(
      prompt.mode === 'system' ? 'Системный' : 'Вставить',
      'Подставить текст промта в поле ввода',
      () => usePrompt(prompt),
    ));
    actions.append(actionButton('✎', 'Изменить промт', () => openPromptEditor(prompt)));
    actions.append(actionButton('✕', 'Удалить промт', () => deletePrompt(prompt)));
    card.append(actions);
    box.append(card);
  }
}

function insertIntoInput(text) {
  const input = $('#input');
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? input.value.length;
  const before = input.value.slice(0, start);
  const after = input.value.slice(end);
  const pad = before && !before.endsWith('\n') ? '\n\n' : '';
  input.value = before + pad + text + after;
  const caret = (before + pad + text).length;
  input.setSelectionRange(caret, caret);
  autosize();
  input.focus();
}

async function usePrompt(prompt) {
  if (!state.chat) await newChat();
  insertIntoInput(prompt.body || '');
  state.activePrompt = prompt;
  const fields = {};
  if (prompt.model && prompt.model !== state.chat.model) fields.model = prompt.model;
  if (typeof prompt.thinking === 'boolean') fields.thinking = prompt.thinking;
  if (typeof prompt.web_search === 'boolean') fields.web_search = prompt.web_search;
  if (Object.keys(fields).length) await patchChat(fields);
  if (prompt.mode === 'system') {
    await patchChat({ system_prompt: prompt.body });
    toast('Промт применён как системный');
  } else {
    toast('Промт вставлен в сообщение');
  }
  updatePromptHint();
}

function updatePromptHint() {
  const hint = $('#prompt-hint');
  hint.innerHTML = '';
  const chat = state.chat;
  if (chat && chat.system_prompt) {
    const short = chat.system_prompt.replace(/\s+/g, ' ').slice(0, 90);
    hint.append(el('span', '', 'Системный промт: ' + short + (chat.system_prompt.length > 90 ? '…' : '')));
    hint.append(actionButton('убрать', 'Убрать системный промт', () => {
      patchChat({ system_prompt: null }).then(updatePromptHint);
    }));
    hint.classList.remove('hidden');
    return;
  }
  if (state.activePrompt) {
    const prompt = state.activePrompt;
    const vars = (prompt.variables || []).length
      ? ' Заполните: ' + prompt.variables.map((name) => '{{' + name + '}}').join(', ')
      : '';
    hint.append(el('span', '', 'Промт: ' + prompt.title + '.' + vars));
    hint.append(actionButton('ок', 'Скрыть подсказку', () => {
      state.activePrompt = null;
      updatePromptHint();
    }));
    hint.classList.remove('hidden');
    return;
  }
  hint.classList.add('hidden');
}

function openPromptEditor(prompt) {
  state.editingPrompt = prompt || null;
  $('#prompt-editor-title').textContent = prompt ? 'Изменить промт' : 'Новый промт';
  $('#pf-title').value = prompt ? prompt.title || '' : '';
  $('#pf-folder').value = prompt ? prompt.folder || '' : '';
  $('#pf-file').value = prompt ? (prompt.file || '').split('/').pop() : '';
  $('#pf-description').value = prompt ? prompt.description || '' : '';
  $('#pf-tags').value = prompt ? (prompt.tags || []).join(', ') : '';
  $('#pf-mode').value = prompt && prompt.mode === 'system' ? 'system' : 'insert';
  $('#pf-body').value = prompt ? prompt.body || '' : '';
  $('#pf-original').value = prompt ? prompt.file || '' : '';
  $('#prompt-editor').classList.remove('hidden');
  $('#pf-title').focus();
}

async function savePromptFromEditor() {
  const payload = {
    title: $('#pf-title').value.trim(),
    folder: $('#pf-folder').value.trim(),
    file: $('#pf-file').value.trim(),
    description: $('#pf-description').value.trim(),
    tags: $('#pf-tags').value.split(',').map((tag) => tag.trim()).filter(Boolean),
    mode: $('#pf-mode').value,
    body: $('#pf-body').value,
  };
  if (!payload.title) return toast('Укажите название промта');
  if (!payload.body.trim()) return toast('Текст промта пуст');
  const original = $('#pf-original').value;
  try {
    const saved = await api('/api/prompts', { method: 'POST', body: payload });
    if (original && original !== saved.file) {
      await api('/api/prompts?path=' + encodeURIComponent(original), { method: 'DELETE' }).catch(() => {});
    }
    $('#prompt-editor').classList.add('hidden');
    state.editingPrompt = null;
    await loadPrompts();
    toast('Промт сохранён: ' + saved.file);
  } catch (err) {
    toast('Не удалось сохранить: ' + err.message);
  }
}

async function deletePrompt(prompt) {
  if (!confirm('Удалить файл промта «' + prompt.title + '»?')) return;
  try {
    await api('/api/prompts?path=' + encodeURIComponent(prompt.id), { method: 'DELETE' });
    await loadPrompts();
    toast('Промт удалён');
  } catch (err) {
    toast(err.message);
  }
}

/* ----------------------------------------------------------- баланс и настройки */

function kvRow(label, value) {
  const row = el('div', 'kv');
  row.append(el('span', '', label), el('span', '', value));
  return row;
}

function settingsSection(body, title, note) {
  const section = el('div', 'settings-section');
  section.append(el('h3', '', title));
  if (note) section.append(el('p', 'section-note', note));
  body.append(section);
  return section;
}

function labeled(text, control) {
  const label = el('label', '', text);
  label.append(control);
  return label;
}

function textInput(value, type = 'text', extra = {}) {
  const input = document.createElement('input');
  input.type = type;
  if (value !== null && value !== undefined) input.value = String(value);
  Object.assign(input, extra);
  return input;
}

function selectInput(options, value) {
  const select = document.createElement('select');
  for (const [optionValue, label] of options) {
    const option = el('option', '', label);
    option.value = String(optionValue);
    select.append(option);
  }
  if (value !== undefined && value !== null) select.value = String(value);
  return select;
}

function settingsGrid(body, columns) {
  const grid = el('div', 'settings-grid');
  for (const column of columns) grid.append(column);
  body.append(grid);
  return grid;
}

function peakMultiplier() {
  const value = state.config && state.config.pricing && state.config.pricing.peak_multiplier;
  return Number(value) || 2;
}

async function refreshUsage() {
  try {
    const usage = await api('/api/usage');
    state.usage = usage;
    $('#usage-mini').textContent = 'Сегодня: ' + fmtMoney(usage.day.cost_usd)
      + ' · 30 дней: ' + fmtMoney(usage.month.cost_usd);
    const badge = $('#peak-badge');
    badge.classList.toggle('hidden', !usage.peak_now);
    badge.textContent = 'пиковый тариф ×' + peakMultiplier();
    const usageBox = $('#settings-usage-live');
    if (usageBox) fillUsageRows(usageBox);
    const peakRow = $('#settings-peak-now');
    if (peakRow) {
      peakRow.textContent = usage.peak_now ? 'пиковый (×' + peakMultiplier() + ')' : 'обычный';
    }
  } catch (err) { /* тихо: статистика вторична */ }
}

function fillUsageRows(box) {
  box.innerHTML = '';
  if (!state.usage) {
    box.append(kvRow('Статистика', 'недоступна'));
    return;
  }
  const { day, week, month, by_model: byModel } = state.usage;
  box.append(kvRow('Сегодня', fmtMoney(day.cost_usd) + ' · запросов: ' + (day.messages || 0)));
  box.append(kvRow('7 дней', fmtMoney(week.cost_usd)));
  box.append(kvRow('30 дней', fmtMoney(month.cost_usd)));
  box.append(kvRow('Токены за 30 дней', '↑ ' + fmtTokens(month.prompt_tokens)
    + ' · кэш ' + fmtTokens(month.cache_hit_tokens)
    + ' · ↓ ' + fmtTokens(month.completion_tokens)));
  for (const item of byModel || []) {
    box.append(kvRow('• ' + item.model, fmtMoney(item.cost_usd)
      + ' · ' + (item.messages || 0) + ' запросов'));
  }
}

async function renderSettings() {
  const body = $('#settings-body');
  body.innerHTML = '';
  if (!state.config) {
    body.append(el('p', 'muted', 'Настройки ещё не загрузились — обновите страницу.'));
    return;
  }
  renderSettingsConnection(body);
  renderSettingsModels(body);
  renderSettingsDefaults(body);
  renderSettingsPricing(body);
  renderSettingsUi(body);
  renderSettingsUsage(body);
}

function renderSettingsConnection(body) {
  const cfg = state.config;
  const section = settingsSection(
    body,
    'Подключение',
    'Ключ API и base URL берутся из .env; остальные настройки сохраняются в config.json.',
  );
  section.append(kvRow('Ключ API', cfg.has_key
    ? 'найден (' + (cfg.key_hint || 'sk-…') + ')'
    : 'НЕ НАЙДЕН — добавьте DEEPSEEK_API_KEY в .env'));
  section.append(kvRow('Base URL', cfg.base_url || '—'));
  const live = el('div', 'settings-live');
  live.id = 'settings-live';
  section.append(live);
  renderSettingsLive();
}

function renderSettingsLive() {
  const live = $('#settings-live');
  if (!live) return;
  live.innerHTML = '';
  const health = state.health;
  if (health && health.balance) {
    const balance = health.balance;
    if (balance.ok === false) {
      live.append(kvRow('Баланс', balance.error || 'недоступен'));
    } else {
      for (const info of balance.balances || []) {
        live.append(kvRow('Баланс ' + (info.currency || ''),
          String(info.total ?? '—') + ' (пополнено ' + String(info.topped_up ?? '—') + ')'));
      }
    }
  } else {
    live.append(kvRow('Баланс', 'нажмите «Проверить ключ…»'));
  }
  const models = state.liveModels;
  if (models) {
    if (!models.ok) {
      live.append(kvRow('Модели API', models.error || 'недоступны'));
    } else {
      for (const model of models.models || []) {
        const bits = [model.id];
        if (model.context_window) bits.push('контекст ' + fmtTokens(model.context_window));
        if (model.max_output_tokens) bits.push('выход ' + fmtTokens(model.max_output_tokens));
        if ((model.input_modalities || []).includes('image')) bits.push('картинки');
        if ((model.effort_levels || []).length) bits.push('effort: ' + model.effort_levels.join('/'));
        live.append(kvRow('Модель API', bits.join(' · ')));
      }
    }
  }
}

function renderSettingsModels(body) {
  const cfg = state.config;
  const section = settingsSection(
    body,
    'Модели и лимиты',
    'Модели — через запятую. Возможности определяют, какие параметры уходят в API.',
  );
  const modelsInput = textInput((cfg.models || []).join(', '));
  modelsInput.id = 's-models';
  modelsInput.placeholder = 'deepseek-flash, deepseek-v4-pro';
  section.append(labeled('Список моделей', modelsInput));

  const defaultSelect = selectInput((cfg.models || []).map((m) => [m, m]), cfg.model_default);
  defaultSelect.id = 's-model-default';
  const output = textInput(cfg.max_output_tokens, 'number',
    { min: 1, max: (cfg.limits && cfg.limits.max_output_tokens) || 393216 });
  output.id = 's-max-output';
  const context = textInput(cfg.max_context_chars, 'number', { min: 1000, max: 2000000, step: 1000 });
  context.id = 's-max-context';
  const timeout = textInput(cfg.request_timeout_sec, 'number', { min: 10, max: 3600 });
  timeout.id = 's-timeout';
  settingsGrid(section, [
    labeled('Модель по умолчанию', defaultSelect),
    labeled('Max output tokens', output),
    labeled('Лимит истории, символов', context),
    labeled('Таймаут чтения, сек', timeout),
  ]);

  const matrix = el('div', 'caps-matrix');
  const head = el('div', 'caps-row');
  head.append(el('span', 'caps-head', 'Модель'),
    el('span', 'caps-head', 'tools'), el('span', 'caps-head', 'title'),
    el('span', 'caps-head', 'vision'));
  matrix.append(head);
  const caps = cfg.model_capabilities || {};
  for (const model of cfg.models || []) {
    const row = el('div', 'caps-row');
    row.dataset.model = model;
    row.append(el('span', 'caps-model', model));
    for (const key of ['tools', 'title', 'vision']) {
      const cell = el('label', 'check');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.dataset.key = key;
      input.checked = !!(caps[model] && caps[model][key]);
      cell.append(input);
      row.append(cell);
    }
    matrix.append(row);
  }
  section.append(matrix);
  section.append(el('p', 'section-note',
    'tools — веб-поиск и чтение ссылок, title — авто-заголовок, vision — картинки. '
    + 'У deepseek-v4-pro tools/title недоступны.'));
}

function renderSettingsDefaults(body) {
  const cfg = state.config;
  const defaults = cfg.defaults || {};
  const section = settingsSection(
    body,
    'Новый чат по умолчанию',
    'Эти значения подставляются при создании чата. Пустое число = параметр не передаётся.',
  );
  const thinking = document.createElement('input');
  thinking.type = 'checkbox';
  thinking.id = 's-default-thinking';
  thinking.checked = defaults.thinking !== false;
  const search = document.createElement('input');
  search.type = 'checkbox';
  search.id = 's-default-web-search';
  search.checked = !!defaults.web_search;
  const readUrl = document.createElement('input');
  readUrl.type = 'checkbox';
  readUrl.id = 's-default-read-url';
  readUrl.checked = defaults.read_url !== false;
  const effort = selectInput([['low', 'low'], ['high', 'high'], ['max', 'max']],
    defaults.reasoning_effort || 'high');
  effort.id = 's-default-effort';
  const temperature = textInput(defaults.temperature, 'number',
    { min: 0, max: 2, step: 0.1, placeholder: 'не задано' });
  temperature.id = 's-default-temperature';
  const topP = textInput(defaults.top_p, 'number',
    { min: 0, max: 1, step: 0.05, placeholder: 'не задано' });
  topP.id = 's-default-top-p';
  const maxTokens = textInput(defaults.max_tokens, 'number',
    { min: 1, max: 393216, placeholder: 'по умолчанию' });
  maxTokens.id = 's-default-max-tokens';

  const flags = el('div', 'check-row');
  for (const [input, text] of [[thinking, 'DeepThink'], [search, 'Веб-поиск'], [readUrl, 'Читать ссылки']]) {
    const label = el('label', 'check');
    label.append(input, document.createTextNode(text));
    flags.append(label);
  }
  section.append(flags);
  settingsGrid(section, [
    labeled('Глубина рассуждений', effort),
    labeled('Temperature', temperature),
    labeled('top_p', topP),
    labeled('Max tokens', maxTokens),
  ]);
}

function renderSettingsPricing(body) {
  const cfg = state.config;
  const pricing = cfg.pricing || {};
  const section = settingsSection(
    body,
    'Тарифы',
    'Цены — $ за 1M токенов в off-peak. Peak = базовые цены × множитель.',
  );
  const multiplier = textInput(pricing.peak_multiplier, 'number', { min: 1, max: 10, step: 0.1 });
  multiplier.id = 's-peak-multiplier';
  const windowsText = (pricing.peak_windows || []).map((pair) => pair[0] + '-' + pair[1]).join(', ');
  const windows = textInput(windowsText);
  windows.id = 's-peak-windows';
  windows.placeholder = '1-4, 6-10';
  const weekdays = document.createElement('input');
  weekdays.type = 'checkbox';
  weekdays.id = 's-weekdays-only';
  weekdays.checked = pricing.weekdays_only !== false;
  const weekdayLabel = el('label', 'check');
  weekdayLabel.append(weekdays, document.createTextNode('Peak только Пн–Пт (UTC)'));
  settingsGrid(section, [
    labeled('Множитель peak', multiplier),
    labeled('Peak-окна, UTC (часы)', windows),
    weekdayLabel,
  ]);

  const head = el('div', 'price-row');
  head.append(el('span', 'caps-head', 'Модель'),
    el('span', 'caps-head', 'кэш (hit)'),
    el('span', 'caps-head', 'вход (miss)'),
    el('span', 'caps-head', 'выход'));
  section.append(head);
  for (const [model, price] of Object.entries(pricing.prices || {})) {
    const row = el('div', 'price-row');
    row.dataset.model = model;
    row.append(el('span', 'model-name', model));
    for (const key of ['hit', 'miss', 'out']) {
      const input = textInput(price[key], 'number', { min: 0, step: 0.0001 });
      input.dataset.key = key;
      row.append(input);
    }
    section.append(row);
  }
  section.append(el('p', 'section-note',
    'Официальные off-peak цены: flash 0.003 / 0.15 / 0.6; v4-pro 0.022 / 0.66 / 1.98.'));
}

function renderSettingsUi(body) {
  const cfg = state.config;
  const section = settingsSection(
    body,
    'Интерфейс и сервер',
    'Host и port применяются после перезапуска (start.bat или python run.py).',
  );
  const theme = selectInput([['dark', 'тёмная'], ['light', 'светлая']], cfg.theme || 'dark');
  theme.id = 's-theme';
  const visionDetail = selectInput([
    ['low', 'low — быстрее и дешевле'],
    ['auto', 'auto — как решит модель'],
    ['high', 'high'],
    ['original', 'original — полное разрешение'],
  ], cfg.vision_detail || 'auto');
  visionDetail.id = 's-vision-detail';
  const sendEnter = document.createElement('input');
  sendEnter.type = 'checkbox';
  sendEnter.id = 's-send-enter';
  sendEnter.checked = cfg.send_on_enter !== false;
  const sendLabel = el('label', 'check');
  sendLabel.append(sendEnter, document.createTextNode('Enter отправляет сообщение'));
  const host = textInput(cfg.host || '127.0.0.1');
  host.id = 's-host';
  const port = textInput(cfg.port || 8000, 'number', { min: 1, max: 65535 });
  port.id = 's-port';
  const autoBrowser = document.createElement('input');
  autoBrowser.type = 'checkbox';
  autoBrowser.id = 's-auto-browser';
  autoBrowser.checked = cfg.auto_open_browser !== false;
  const browserLabel = el('label', 'check');
  browserLabel.append(autoBrowser, document.createTextNode('Открывать браузер при старте'));
  settingsGrid(section, [
    labeled('Тема', theme),
    labeled('Детализация картинок', visionDetail),
    sendLabel,
    labeled('Host', host),
    labeled('Port', port),
    browserLabel,
  ]);
}

function renderSettingsUsage(body) {
  const cfg = state.config;
  const section = settingsSection(
    body,
    'Расход по журналу',
    'Журнал независим от сообщений: удаление или перегенерация ответа не скрывает траты.',
  );
  const usageBox = el('div');
  usageBox.id = 'settings-usage-live';
  section.append(usageBox);
  fillUsageRows(usageBox);

  const peakRow = el('div', 'kv');
  const peakValue = el('span', '', state.usage && state.usage.peak_now
    ? 'пиковый (×' + peakMultiplier() + ')' : 'обычный');
  peakValue.id = 'settings-peak-now';
  peakRow.append(el('span', '', 'Тариф сейчас'), peakValue);
  section.append(peakRow);

  const paths = cfg.paths || {};
  section.append(kvRow('Картинки', paths.uploads || 'data\\\\uploads'));

  section.append(kvRow('База данных', paths.db || 'data\\app.db'));
  section.append(kvRow('Промты', paths.prompts || 'prompts\\'));
  section.append(kvRow('Конфиг', paths.config || 'config.json'));
  section.append(kvRow('Версия', cfg.version || '—'));
}

function parsePeakWindows(text) {
  const parts = String(text || '').split(',').map((part) => part.trim()).filter(Boolean);
  const windows = [];
  for (const part of parts) {
    const match = part.match(/^(\d{1,2})\s*[-–]\s*(\d{1,2})$/);
    if (!match) return null;
    const start = Number(match[1]);
    const end = Number(match[2]);
    if (!(start >= 0 && end <= 24 && start < end)) return null;
    windows.push([start, end]);
  }
  return windows;
}

function collectSettings() {
  const models = $('#s-models').value.split(',').map((name) => name.trim()).filter(Boolean);
  if (!models.length) {
    toast('Укажите хотя бы одну модель');
    return null;
  }
  let defaultModel = $('#s-model-default').value;
  if (!models.includes(defaultModel)) defaultModel = models[0];

  const capabilities = {};
  for (const row of $$('#settings-body .caps-row[data-model]')) {
    const model = row.dataset.model;
    capabilities[model] = {};
    for (const input of row.querySelectorAll('input[data-key]')) {
      capabilities[model][input.dataset.key] = input.checked;
    }
  }

  const defaults = {
    thinking: $('#s-default-thinking').checked,
    web_search: $('#s-default-web-search').checked,
    read_url: $('#s-default-read-url').checked,
    reasoning_effort: $('#s-default-effort').value,
    temperature: numberOrNull($('#s-default-temperature').value),
    top_p: numberOrNull($('#s-default-top-p').value),
    max_tokens: numberOrNull($('#s-default-max-tokens').value),
  };

  const windows = parsePeakWindows($('#s-peak-windows').value);
  if (windows === null) {
    toast('Peak-окна: формат «1-4, 6-10» (часы UTC)');
    return null;
  }

  const prices = {};
  for (const row of $$('#settings-body .price-row[data-model]')) {
    const item = {};
    for (const input of row.querySelectorAll('input[data-key]')) {
      const num = numberOrNull(input.value);
      if (num === null || num < 0) {
        toast('Цены должны быть неотрицательными числами');
        return null;
      }
      item[input.dataset.key] = num;
    }
    prices[row.dataset.model] = item;
  }

  const numeric = {
    max_output_tokens: numberOrNull($('#s-max-output').value),
    max_context_chars: numberOrNull($('#s-max-context').value),
    request_timeout_sec: numberOrNull($('#s-timeout').value),
    port: numberOrNull($('#s-port').value),
  };
  for (const [key, value] of Object.entries(numeric)) {
    if (value === null) {
      toast('Заполните числовое поле: ' + key);
      return null;
    }
  }

  return {
    models,
    model_default: defaultModel,
    model_capabilities: capabilities,
    max_output_tokens: numeric.max_output_tokens,
    max_context_chars: numeric.max_context_chars,
    request_timeout_sec: numeric.request_timeout_sec,
    defaults,
    pricing: {
      peak_multiplier: numberOrNull($('#s-peak-multiplier').value) || 1,
      weekdays_only: $('#s-weekdays-only').checked,
      peak_windows: windows,
      prices,
    },
    theme: $('#s-theme').value,
    vision_detail: $('#s-vision-detail').value,
    send_on_enter: $('#s-send-enter').checked,
    host: $('#s-host').value.trim(),
    port: numeric.port,
    auto_open_browser: $('#s-auto-browser').checked,
  };
}

function refreshConfigUi() {
  if (!state.config) return;
  const models = state.config.models || [];
  if (!models.includes(state.selectedModel)) state.selectedModel = state.config.model_default;
  applyTheme(state.config.theme);
  updateComposerHint();
  fillModelSelect($('#model-select'), (state.chat && state.chat.model) || state.selectedModel);
}

async function saveSettings() {
  const payload = collectSettings();
  if (!payload) return;
  try {
    state.config = await api('/api/config', { method: 'PUT', body: payload });
    refreshConfigUi();
    if (state.chat) syncHeader();
    renderSettings();
    refreshUsage();
    toast('Настройки сохранены. Host/port — после перезапуска.', 5000);
  } catch (err) {
    toast('Не удалось сохранить: ' + err.message, 7000);
  }
}

async function resetSettings() {
  if (!confirm('Вернуть заводские настройки? Модели, тарифы, дефолты и тема сбросятся.')) return;
  try {
    state.config = await api('/api/config/reset', { method: 'POST' });
    refreshConfigUi();
    if (state.chat) syncHeader();
    renderSettings();
    refreshUsage();
    toast('Настройки сброшены');
  } catch (err) {
    toast('Не удалось сбросить: ' + err.message, 6000);
  }
}

function updateComposerHint() {
  const enter = !state.config || state.config.send_on_enter !== false;
  const sendHint = enter
    ? 'Enter — отправить, Shift+Enter — новая строка'
    : 'Ctrl+Enter — отправить, Enter — новая строка';
  $('#composer-hint').textContent = sendHint + ' · Ctrl+K — поиск';
}

async function checkBalance() {
  try {
    const [health, models] = await Promise.all([api('/api/health'), api('/api/models')]);
    state.health = health;
    state.liveModels = models;
    renderSettingsLive();
    if (health.balance && health.balance.ok === false) {
      toast(health.balance.error || 'Баланс недоступен', 6000);
    } else if (!models.ok) {
      toast('Ключ работает, но список моделей не получен: ' + models.error, 7000);
    } else {
      const names = (models.models || []).map((model) => model.id).join(', ');
      toast('Ключ работает. Модели API: ' + (names || '—'), 6000);
    }
  } catch (err) {
    toast('Ошибка проверки: ' + err.message, 6000);
  }
}

/* ------------------------------------------------------- параметры чата */

function updateChatCapsNote() {
  const model = $('#cs-model').value;
  const caps = modelCaps(model);
  $('#cs-web-search').disabled = !caps.tools;
  $('#cs-read-url').disabled = !caps.tools;
  if (!caps.tools) {
    $('#cs-web-search').checked = false;
    $('#cs-read-url').checked = false;
  }
  $('#cs-note').textContent = (caps.tools
    ? 'Модель поддерживает веб-инструменты и авто-заголовок: ' + (caps.title ? 'да' : 'нет') + '.'
    : 'Для этой модели веб-поиск и чтение ссылок недоступны.')
    + (caps.vision ? ' Картинки поддерживаются.' : ' Картинки не поддерживаются.');
}

async function openChatSettings() {
  if (!state.chat) {
    try { await newChat(); } catch (err) { return toast(err.message); }
  }
  if (!state.chat) return;
  await loadFolders();
  const chat = state.chat;
  $('#cs-title').value = chat.title || '';
  $('#cs-system').value = chat.system_prompt || '';
  fillModelSelect($('#cs-model'), chat.model);
  const folder = $('#cs-folder');
  folder.innerHTML = '';
  const none = el('option', '', 'Без папки');
  none.value = '';
  folder.append(none);
  for (const item of state.folders) {
    const option = el('option', '', item.name);
    option.value = String(item.id);
    folder.append(option);
  }
  folder.value = chat.folder_id ? String(chat.folder_id) : '';
  $('#cs-thinking').value = chat.thinking ? '1' : '0';
  $('#cs-effort').value = chat.reasoning_effort || 'high';
  $('#cs-max-tokens').value = chat.max_tokens ?? '';
  $('#cs-temperature').value = chat.temperature ?? '';
  $('#cs-top-p').value = chat.top_p ?? '';
  $('#cs-web-search').checked = !!chat.web_search;
  $('#cs-read-url').checked = !!chat.read_url;
  $('#cs-pinned').checked = !!chat.pinned;
  $('#cs-archived').checked = !!chat.archived;
  updateChatCapsNote();
  $('#chat-settings-panel').classList.remove('hidden');
}

async function saveChatSettings() {
  if (!state.chat) return;
  const title = $('#cs-title').value.trim();
  const payload = {
    system_prompt: $('#cs-system').value.trim() ? $('#cs-system').value : null,
    folder_id: $('#cs-folder').value ? Number($('#cs-folder').value) : null,
    model: $('#cs-model').value,
    thinking: $('#cs-thinking').value === '1',
    reasoning_effort: $('#cs-effort').value,
    max_tokens: numberOrNull($('#cs-max-tokens').value),
    temperature: numberOrNull($('#cs-temperature').value),
    top_p: numberOrNull($('#cs-top-p').value),
    web_search: $('#cs-web-search').checked,
    read_url: $('#cs-read-url').checked,
    pinned: $('#cs-pinned').checked,
    archived: $('#cs-archived').checked,
  };
  if (title) payload.title = title;
  try {
    state.chat = await api('/api/chats/' + state.chat.id, { method: 'PATCH', body: payload });
    closePanel('chat-settings-panel');
    syncHeader();
    await loadChats();
    await loadFolders();
    renderChatList();
    toast('Параметры чата сохранены');
  } catch (err) {
    toast('Не удалось сохранить: ' + err.message, 6000);
  }
}

async function createChatFolder() {
  const name = prompt('Название новой папки');
  if (!name || !name.trim()) return;
  try {
    const folder = await api('/api/folders', { method: 'POST', body: { name: name.trim() } });
    await loadFolders();
    const select = $('#cs-folder');
    const option = el('option', '', folder.name);
    option.value = String(folder.id);
    select.append(option);
    select.value = String(folder.id);
    toast('Папка создана');
  } catch (err) {
    toast(err.message);
  }
}


function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

async function exportAll() {
  const button = $('#export-all');
  button.disabled = true;
  try {
    const response = await fetch('/api/export/all');
    if (!response.ok) {
      let message = response.status + ' ' + response.statusText;
      try { const data = await response.json(); message = data.detail || message; } catch (err) { /* ignore */ }
      throw new Error(message);
    }
    const disposition = response.headers.get('Content-Disposition') || '';
    const match = disposition.match(/filename="?([^";]+)"?/i);
    const filename = match ? match[1] : 'deepseek-local-export.zip';
    downloadBlob(await response.blob(), filename);
    toast('Архив со всеми данными скачан');
  } catch (err) {
    toast('Не удалось экспортировать: ' + err.message, 6000);
  } finally {
    button.disabled = false;
  }
}

async function exportChat() {
  if (!state.chat) return toast('Нет открытого чата');
  try {
    const data = await api('/api/chats/' + state.chat.id + '/export');
    const blob = new Blob([data.content || ''], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = data.filename || 'chat.md';
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    toast('Чат сохранён в файл');
  } catch (err) {
    toast(err.message);
  }
}

/* ------------------------------------------------------------ панели/окна */

function openPanel(id) {
  if (id === 'chat-settings-panel') {
    openChatSettings();
    return;
  }
  $('#' + id).classList.remove('hidden');
  if (id === 'prompts-panel') loadPrompts();
  if (id === 'settings-panel') {
    renderSettings();
    refreshUsage();
  }
}

function closePanel(id) {
  $('#' + id).classList.add('hidden');
}

/* ------------------------------------------------------------- события */

async function toggleChatFlag(field) {
  const chat = state.chat || (await newChat());
  if ((field === 'web_search' || field === 'read_url') && !modelCaps(chat.model).tools) {
    return toast('Модель ' + chat.model + ' не поддерживает веб-инструменты');
  }
  await patchChat({ [field]: !chat[field] });
}

function focusChatSearch() {
  const sidebar = $('#sidebar');
  sidebar.classList.remove('collapsed');
  if (window.innerWidth <= 900) sidebar.classList.add('open');
  const search = $('#chat-search');
  search.focus();
  search.select();
}

function modalIsOpen() {
  return $$('.modal').some((modal) => !modal.classList.contains('hidden'));
}

function handleHotkeys(event) {
  if (event.isComposing) return;
  const mod = event.ctrlKey || event.metaKey;
  const key = event.key.toLowerCase();
  if (key === 'escape') {
    $$('.modal').forEach((modal) => modal.classList.add('hidden'));
    $('#prompts-panel').classList.add('hidden');
    $('#sidebar').classList.remove('open');
    return;
  }
  if (mod && !event.shiftKey && key === 'k') {
    event.preventDefault();
    focusChatSearch();
    return;
  }
  if (mod && event.shiftKey && key === 'e') {
    event.preventDefault();
    exportChat();
    return;
  }
  if (event.altKey && !mod && !event.shiftKey && key === 'n') {
    event.preventDefault();
    if (modalIsOpen()) return;
    if (state.streaming) return toast('Дождитесь ответа или нажмите «Стоп»');
    newChat().catch((err) => toast(err.message));
  }
}

function wireEvents() {
  $('#new-chat').addEventListener('click', () => {
    if (state.streaming) return toast('Дождитесь ответа или нажмите «Стоп»');
    newChat().catch((err) => toast(err.message));
  });
  $('#toggle-sidebar').addEventListener('click', () => {
    if (window.innerWidth <= 900) $('#sidebar').classList.toggle('open');
    else $('#sidebar').classList.toggle('collapsed');
  });
  $('#chat-search').addEventListener('input', debounce(loadChats, 250));
  $('#chat-view').addEventListener('change', (event) => {
    state.chatFilter = event.target.value === 'archive' ? 'archive' : 'active';
    loadChats();
  });
  $('#folder-filter').addEventListener('change', (event) => {
    state.folderFilter = event.target.value;
    loadChats();
  });

  $('#model-select').addEventListener('change', (event) => {
    state.selectedModel = event.target.value;
    if (!state.chat) return;
    const fields = { model: event.target.value };
    if (!modelCaps(event.target.value).tools && (state.chat.web_search || state.chat.read_url)) {
      fields.web_search = false;
      fields.read_url = false;
      toast('Для модели ' + event.target.value + ' веб-инструменты отключены');
    }
    if (!modelCaps(event.target.value).vision && state.attachments.length) {
      clearAttachments();
      toast('Для модели ' + event.target.value + ' картинки отключены — вложения убраны');
    }
    patchChat(fields);
  });
  $('#toggle-thinking').addEventListener('click', () => toggleChatFlag('thinking').catch((err) => toast(err.message)));
  $('#toggle-search').addEventListener('click', () => toggleChatFlag('web_search').catch((err) => toast(err.message)));
  $('#toggle-read-url').addEventListener('click', () => toggleChatFlag('read_url').catch((err) => toast(err.message)));
  $('#effort-select').addEventListener('change', (event) => {
    if (state.chat) patchChat({ reasoning_effort: event.target.value }).catch((err) => toast(err.message));
  });

  $('#send').addEventListener('click', () => sendCurrent());
  $('#stop').addEventListener('click', stopStream);
  $('#export-chat').addEventListener('click', exportChat);
  $('#export-all').addEventListener('click', exportAll);
  $('#attach-btn').addEventListener('click', () => $('#attachment-input').click());
  $('#attachment-input').addEventListener('change', (event) => {
    addFiles(event.target.files);
    event.target.value = '';
  });
  $('#open-chat-settings').addEventListener('click', () => openPanel('chat-settings-panel'));
  $('#cs-save').addEventListener('click', saveChatSettings);
  $('#cs-new-folder').addEventListener('click', createChatFolder);
  $('#cs-model').addEventListener('change', updateChatCapsNote);

  const input = $('#input');
  input.addEventListener('input', autosize);
  input.addEventListener('keydown', (event) => {
    if (event.isComposing) return;
    const enterSends = !state.config || state.config.send_on_enter !== false;
    const plainEnter = event.key === 'Enter'
      && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey;
    const ctrlEnter = event.key === 'Enter'
      && (event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey;
    if (enterSends ? plainEnter : ctrlEnter) {
      event.preventDefault();
      sendCurrent();
    }
  });
  input.addEventListener('paste', (event) => {
    const items = Array.from((event.clipboardData && event.clipboardData.items) || []);
    const files = items
      .filter((item) => item.kind === 'file' && item.type.startsWith('image/'))
      .map((item) => item.getAsFile())
      .filter(Boolean);
    if (files.length) {
      event.preventDefault();
      addFiles(files);
    }
  });

  const composer = $('#composer');
  let dragDepth = 0;
  composer.addEventListener('dragenter', (event) => {
    event.preventDefault();
    dragDepth += 1;
    composer.classList.add('drag-over');
  });
  composer.addEventListener('dragover', (event) => {
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
  });
  composer.addEventListener('dragleave', () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) composer.classList.remove('drag-over');
  });
  composer.addEventListener('drop', (event) => {
    event.preventDefault();
    dragDepth = 0;
    composer.classList.remove('drag-over');
    const files = Array.from((event.dataTransfer && event.dataTransfer.files) || []);
    if (files.length) addFiles(files);
  });

  $('#open-prompts').addEventListener('click', () => openPanel('prompts-panel'));
  $('#open-settings').addEventListener('click', () => openPanel('settings-panel'));
  $('#reload-prompts').addEventListener('click', loadPrompts);
  $('#new-prompt').addEventListener('click', () => openPromptEditor(null));
  $('#prompt-search').addEventListener('input', (event) => {
    state.promptQuery = event.target.value;
    renderPrompts();
  });
  $('#pf-save').addEventListener('click', savePromptFromEditor);
  $('#pf-cancel').addEventListener('click', () => closePanel('prompt-editor'));
  $('#check-balance').addEventListener('click', checkBalance);
  $('#settings-save').addEventListener('click', saveSettings);
  $('#settings-reset').addEventListener('click', resetSettings);

  $$('[data-close]').forEach((button) => {
    button.addEventListener('click', () => closePanel(button.dataset.close));
  });
  $$('.modal').forEach((modal) => {
    modal.addEventListener('click', (event) => {
      if (event.target === modal) modal.classList.add('hidden');
    });
  });
  document.addEventListener('keydown', handleHotkeys);
}

/* ------------------------------------------------------------------ старт */

async function init() {
  state.emptyHtml = $('#messages').innerHTML;
  wireEvents();

  try {
    state.config = await api('/api/config');
    state.selectedModel = state.config.model_default;
    applyTheme(state.config.theme);
    fillModelSelect($('#model-select'), state.selectedModel);
    updateComposerHint();
    if (state.config.has_key === false) {
      toast('Ключ API не найден: добавьте DEEPSEEK_API_KEY в .env и перезапустите сервер', 9000);
    }
  } catch (err) {
    toast('Не удалось загрузить конфигурацию: ' + err.message, 6000);
  }

  await loadFolders();
  await loadChats();
  refreshUsage();
  if (state.chats.length) {
    await openChat(state.chats[0].id);
  } else {
    renderMessages();
    syncHeader();
  }
  syncToolAvailability();
  autosize();
}

init();
