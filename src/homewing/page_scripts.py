"""JavaScript that reads a page: its visible controls, what each one is called, and its text."""

COLLECT = r"""
() => {
  const SEL = 'a[href],button,input,textarea,select,summary,[contenteditable=""],[contenteditable=true],' +
    '[role=button],[role=link],[role=tab],[role=menuitem],[role=option],[role=checkbox],[role=radio],' +
    '[role=switch],[role=combobox],[role=textbox],[role=searchbox],[onclick]';
  const els = [];
  const walk = root => {
    for (const el of root.querySelectorAll(SEL)) els.push(el);
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot);
  };
  walk(document);
  // Only popups that can really be seen: many pages keep closed ones around, hidden.
  const modals = [...document.querySelectorAll('dialog:modal,[aria-modal=true]')].filter(m => {
    const r = m.getBoundingClientRect();
    return r.width > 40 && r.height > 20 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth &&
      (!m.checkVisibility || m.checkVisibility({opacityProperty: true, visibilityProperty: true}));
  });
  const on = el => { const r = el.getBoundingClientRect(); return r.bottom >= 0 && r.top <= innerHeight; };
  const usable = els.filter(el => {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4 || r.bottom + scrollY < 0 || r.right < 0 || r.left > innerWidth) return false;
    if (el.disabled || el.type === 'hidden') return false;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
    // Skip what an open popup covers: it cannot be clicked, and listing it misleads the model.
    return !modals.length || modals.some(m => m.contains(el));
  });
  // What is on screen first, then the rest of the page.
  return [...usable.filter(on).slice(0, 150), ...usable.filter(el => !on(el)).slice(0, 600)];
}
"""

DESCRIBE = r"""
el => {
  if (!el || !el.isConnected) return null;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
  const isInput = tag === 'input' || tag === 'textarea' || tag === 'select';
  const root = el.getRootNode();
  const own = l => { if (!l) return ''; const c = l.cloneNode(true);  // a <label> can wrap the control and its options
    c.querySelectorAll('select,input,textarea,button,script,style').forEach(n => n.remove()); return c.textContent; };
  const byId = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
    .map(id => root.getElementById && root.getElementById(id)).filter(Boolean).map(n => n.textContent).join(' ');
  const img = el.querySelector && el.querySelector('img[alt],svg title,[aria-label]');
  const pressable = ['submit', 'button', 'reset', 'image'].includes(type);
  // Many forms leave a control unnamed, with its name as plain text beside it.
  const beside = () => {
    const first = type === 'checkbox' || type === 'radio' ? ['nextSibling', 'previousSibling'] : ['previousSibling'];
    for (const way of first)
      for (let n = el[way], i = 0; n && i < 4; n = n[way], i++) {
        if (n.nodeType === 1 && (n.matches('input,select,textarea,button,script,style') || n.querySelector('input,select,textarea'))) break;
        const words = n.nodeType === 8 ? '' : clean(n.textContent);
        if (words) return words.slice(0, 60);
      }
    return '';
  };
  const label = clean(byId) || clean(el.getAttribute('aria-label')) ||
    (isInput ? clean(own(el.labels && el.labels[0])) : '') ||
    (isInput ? '' : clean(el.innerText)) || (pressable ? clean(el.value) || (type === 'submit' ? 'Submit' : '') : '') ||
    clean(el.getAttribute('placeholder')) || clean(el.getAttribute('title')) || clean(el.getAttribute('alt')) ||
    (img ? clean(img.getAttribute('alt') || img.getAttribute('aria-label') || img.textContent) : '') ||
    (isInput && !pressable ? beside() : '') || clean(el.getAttribute('name')) || (tag === 'a' && /^http/.test(el.href) ? clean(new URL(el.href).pathname).slice(0, 60) : '') || (tag === 'select' ? clean(el.options[0] && el.options[0].text) : '');
  const editable = el.isContentEditable || tag === 'textarea' || (tag === 'input' &&
    !['checkbox', 'radio', 'button', 'submit', 'reset', 'image', 'file', 'range', 'color'].includes(type));
  const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
  const secret = type === 'password' || /cc-|password|one-time-code/.test(auto);
  const KNOWN = ['button', 'link', 'tab', 'menuitem', 'option', 'checkbox', 'radio', 'switch', 'combobox', 'textbox',
    'searchbox'];
  const said = (el.getAttribute('role') || '').toLowerCase();  // free text, so only known values are passed on
  const role = KNOWN.includes(said) ? said : (tag === 'a' ? 'link' : pressable ? 'button' : editable ? 'field' :
    tag === 'input' ? (KNOWN.includes(type) ? type : 'field') : tag === 'select' ? 'select' : 'button');
  const dialog = el.closest('dialog,[role=dialog],[role=alertdialog]');
  const head = dialog && (dialog.querySelector('h1,h2,h3,[role=heading]') || dialog);
  const form = el.closest('form');
  // Every other name this control goes by. The page can make them disagree, so all of them are checked for risk.
  const also = [isInput ? '' : clean(el.innerText), pressable ? clean(el.value) : '', clean(el.getAttribute('title')),
    clean(el.getAttribute('aria-label')), label].map(s => s.slice(0, 2000)).filter((s, i, a) => s && a.indexOf(s) === i);
  const row = el.closest('tr,li,[role=row],[role=listitem],article,dd');
  let near = '';
  if (row) {
    const words = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
    while (words.nextNode() && near.length < 200)
      if (!words.currentNode.parentElement.closest('button,[role=button],select,script,style')) near += ' ' + words.currentNode.textContent;
    near = clean(near);
  }
  const pressesForm = form && (pressable || tag === 'button');
  const entered = pressesForm ? [...form.elements].filter(f => f.value && !['hidden', 'submit', 'button', 'password',
    'checkbox', 'radio'].includes(f.type)).slice(0, 8).map(f => [clean(f.getAttribute('aria-label') ||
    own(f.labels && f.labels[0]) || f.placeholder || f.name), (f.value || '').slice(0, 1000),
    /cc-|password|one-time-code/.test((f.getAttribute('autocomplete') || '').toLowerCase())]) : [];
  const digits = el.getAttribute('inputmode') === 'numeric' && el.maxLength > 0 && el.maxLength <= 8 &&
    (!label || /code|digit|pin|otp/i.test(label) && !/zip|post/i.test(label));
  return {
    role, label: label.slice(0, 120), also, near: near.slice(0, 80), entered, editable, secret: secret || digits,
    hint: editable ? [el.getAttribute('name'), el.id, el.getAttribute('placeholder'), beside()].map(s => clean((s || '')
      .replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[_-]/g, ' ')).slice(0, 80)).join('|') : '',
    file: type === 'file', nav: !!el.closest('nav,header,footer,[role=navigation]'),
    select: tag === 'select' ? [...el.options].slice(0, 20).map(o => clean(o.text).slice(0, 60)) : null,
    value: secret || digits || !isInput || pressable || type === 'checkbox' || type === 'radio' ? '' : tag === 'select' ?
      clean(el.selectedOptions[0] && el.selectedOptions[0].text) : clean(el.value).slice(0, 80),
    checked: (type === 'checkbox' || type === 'radio') ? el.checked : el.getAttribute('aria-checked') === 'true',
    search: type === 'search' || role === 'searchbox' || !!el.closest('[role=search]') ||
      (editable && (/\bsearch\b/i.test(label) || /^(q|query|search)$/i.test(label))),
    dialog: head ? clean(head.innerText).slice(0, 200) : '',
    sensitive_form: !!form && !!form.querySelector('input[type=password],[autocomplete*="cc-"]'),
    href: tag === 'a' ? el.href : '',
  };
}
"""

TEXT = r"""
full => {
  // A list page has many articles, one for each card, so an article counts as the content only when it is alone.
  const cards = document.querySelectorAll('article');
  // A wiki's own element for the article leaves out its toolbars and appeals for money.
  let main = document.querySelector('#mw-content-text') || document.querySelector('main,[role=main]') || (cards.length === 1 ? cards[0] : null) || document.body;
  if (main && (main.innerText || '').trim().length < 200) main = document.body;
  if (!main) return '';
  if (full) return (main.innerText || '').replace(/\n{3,}/g, '\n\n').slice(0, 60000);
  const out = []; let size = 0;
  const it = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  while (it.nextNode() && size < 1800) {
    const text = it.currentNode.textContent.replace(/\s+/g, ' ').trim();
    const parent = it.currentNode.parentElement;
    if (text.length < 3 || !parent || parent.closest('script,style,noscript,button,a,select,textarea')) continue;
    range.selectNodeContents(it.currentNode);
    const r = range.getBoundingClientRect();
    if (!r.height || r.bottom < 0 || r.top > innerHeight) continue;
    if (parent.checkVisibility && !parent.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    out.push(text); size += text.length;
  }
  return out.join('\n').slice(0, 1800);
}
"""

# The control that really has the keyboard, looking into open shadow roots. An iframe is returned as it is.
ACTIVE = r"""
() => {
  let el = document.activeElement;
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  return el;
}
"""

# The page's main list: the biggest group of like elements side by side, outside menus. Counting is hard for a small
# model, so "the second book" is worked out from this.
ITEMS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const groups = new Map();
  for (const el of document.querySelectorAll('body li, body tr, body article, body section, body div, body dd')) {
    const text = clean(el.textContent);
    if (text.length < 2 || el.closest('nav,header,footer,aside,[role=navigation],dialog')) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 8 || (el.checkVisibility && !el.checkVisibility())) continue;
    const kind = el.tagName + '.' + (el.classList[0] || '');
    if (!groups.has(el.parentElement)) groups.set(el.parentElement, new Map());
    const here = groups.get(el.parentElement);
    if (!here.has(kind)) here.set(kind, []);
    here.get(kind).push([el, text]);
  }
  const longest = el => [...el.querySelectorAll('a[href]')].map(a => clean(a.textContent)).reduce((a, b) => b.length > a.length ? b : a, '');
  let best = [], most = 0;
  for (const here of groups.values()) for (const group of here.values()) {
    if (group.length < 3) continue;
    let score = 0;
    for (const [el, text] of group.slice(0, 100)) score += Math.min(text.length, 200) + 2 * Math.min(longest(el).length, 80);
    if (score > most) { most = score; best = group; }
  }
  return best.slice(0, 200).map(([el]) => {
    const text = clean(el.innerText), name = longest(el);
    const a = el.querySelector('h1 a[href],h2 a[href],h3 a[href],h4 a[href]') ||
      [...el.querySelectorAll('a[href]')].find(a => clean(a.textContent) === name && name.length >= text.length / 4);
    const full = a ? clean(a.getAttribute('title')) : '';
    return {text: text.length > 400 ? text.slice(0, 200) + ' ... ' + text.slice(-190) : text, name: (full.length > name.length ? full : a ? clean(a.textContent) : '').slice(0, 200), href: a ? a.href : ''};
  });
}
"""
