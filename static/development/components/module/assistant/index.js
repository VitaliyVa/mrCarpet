/**
 * Site chat bot widget (bottom-right). Backend: assistant/ (Django).
 *
 *  GET  /api/assistant/config/                   category tiles for the picker
 *  POST /api/assistant/message/                  {message, conversation_id?}
 *  GET  /api/assistant/conversations/<id>/       history
 *  POST /api/assistant/conversations/<id>/order-placed/ {token, order_number}
 *
 * The bot never places an order itself. It shows a card; the buyer's click
 * on «Підтвердити» posts the card to /api/create-order/, the same endpoint
 * the checkout form uses, so the order gets the usual Telegram card, letter,
 * stock change and GA4 events.
 *
 * Extras: expand to a big window, drag-resize from the top-left corner,
 * sync between tabs (localStorage "storage" events), and recovery of a
 * message whose reply never arrived (page closed, network dropped).
 */
import "./index.scss";
import { updateCountBadge } from "../../../utils/updateCountBadge";
import { trackEcommerce, trackEvent, CURRENCY } from "../../../utils/analytics";

const KEYS = {
  conv: "mrc_assistant_conversation",
  draft: "mrc_assistant_draft",
  size: "mrc_assistant_size",
  sync: "mrc_assistant_sync",
  inflight: "mrc_assistant_inflight",
  teaser: "mrc_assistant_teaser",
  open: "mrc_assistant_open",
  pos: "mrc_assistant_pos",
};
const SHOW_CART = "Показати кошик";
const LIMIT = 500;
const MIN_W = 340;
const MIN_H = 460;
const PICK_RUG = "Підібрати килим";
const SUGGESTIONS = [
  { text: PICK_RUG, icon: "rug" },
  { text: "Доставка і оплата", icon: "truck" },
  { text: "Оформити замовлення в чаті", icon: "bag" },
];
const THINKING = ["Шукаю в каталозі…", "Перевіряю наявність…", "Підбираю варіанти…"];
const TAB_ID = Math.random().toString(36).slice(2);
const reduceMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const isPhone = () => window.matchMedia("(max-width: 520px)").matches;
// A touch phone or tablet (AR there); isPhone() above is only about layout.
const isPhoneDevice = () => window.matchMedia("(pointer: coarse) and (max-width: 1024px)").matches;

const local = {
  get(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (e) {
      return null;
    }
  },
  set(key, value) {
    try {
      if (value === null || value === undefined) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, value);
    } catch (e) {
      /* private mode */
    }
  },
  json(key) {
    try {
      return JSON.parse(this.get(key) || "null");
    } catch (e) {
      return null;
    }
  },
};

const session = {
  get(key) {
    try {
      return window.sessionStorage.getItem(key);
    } catch (e) {
      return null;
    }
  },
  set(key, value) {
    try {
      if (value === null || value === undefined) window.sessionStorage.removeItem(key);
      else window.sessionStorage.setItem(key, value);
    } catch (e) {
      /* private mode */
    }
  },
};

function cookie(name) {
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

/** fetch with axios-like errors: rejects with {response: {status, data, headers}}. */
async function request(method, url, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 60000);
  try {
    const res = await fetch(url, {
      method,
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        ...(body ? { "Content-Type": "application/json" } : {}),
        "X-CSRFToken": cookie("csrftoken"),
      },
      body: body ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });
    let data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    if (!res.ok) {
      const error = new Error(`HTTP ${res.status}`);
      error.response = { status: res.status, data: data || {}, headers: { "retry-after": res.headers.get("Retry-After") } };
      throw error;
    }
    return { data };
  } finally {
    clearTimeout(timer);
  }
}

const api = {
  get: (path) => request("GET", `/api/assistant${path}`),
  post: (path, body) => request("POST", `/api/assistant${path}`, body),
};

// ── tiny safe markdown: escape everything, then **bold**, [links](/x/), lists ──
function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeHref(url) {
  const raw = String(url || "").trim();
  if (/^\/(?!\/)/.test(raw)) return raw;
  try {
    const parsed = new URL(raw);
    // Only our own pages, phone and email: a reply can never send the buyer
    // to an outside site, even if someone talks the model into writing one.
    if (parsed.origin === window.location.origin) return parsed.pathname + parsed.search + parsed.hash;
    if (parsed.protocol === "tel:" || parsed.protocol === "mailto:") return parsed.href;
    // The shop's own Telegram, where buyers are asked to write.
    if (parsed.origin === "https://t.me" && /^\/mrcarpet24\/?$/i.test(parsed.pathname)) return parsed.href;
  } catch (e) {
    /* not a URL */
  }
  return null;
}

function inline(text) {
  let html = escapeHtml(text);
  html = html.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (match, label, url) => {
    const href = safeHref(url.replace(/&amp;/g, "&"));
    if (!href) return label;
    const external = /^https:/.test(href);
    return `<a href="${escapeHtml(href)}"${external ? ' target="_blank" rel="noopener"' : ""}>${label}</a>`;
  });
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/(\+380[\d\s]{9,13}\d)/g, (m) => `<a href="tel:${m.replace(/\s/g, "")}">${m}</a>`);
  return html;
}

export function renderMarkdown(text) {
  const lines = String(text || "").split(/\n/);
  let html = "";
  let list = null;
  const closeList = () => {
    if (list) {
      html += `</${list}>`;
      list = null;
    }
  };
  let table = null;
  const closeTable = () => {
    if (!table) return;
    const rows = table.filter((r) => !/^\s*\|?\s*:?-{2,}/.test(r));
    html += '<div class="assistant-table"><table>';
    rows.forEach((row, i) => {
      const cells = row.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|");
      const tag = i === 0 ? "th" : "td";
      html += `<tr>${cells.map((c) => `<${tag}>${inline(c.trim())}</${tag}>`).join("")}</tr>`;
    });
    html += "</table></div>";
    table = null;
  };
  lines.forEach((line) => {
    if (/^\s*\|.*\|\s*$/.test(line)) {
      closeList();
      (table = table || []).push(line);
      return;
    }
    closeTable();
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (bullet || numbered) {
      const kind = bullet ? "ul" : "ol";
      if (list !== kind) {
        closeList();
        html += `<${kind}>`;
        list = kind;
      }
      html += `<li>${inline((bullet || numbered)[1])}</li>`;
      return;
    }
    closeList();
    if (line.trim()) html += `<p>${inline(line)}</p>`;
  });
  closeList();
  closeTable();
  return html;
}

/** Size to try on: the one the reply named (it comes first), unless that is a
 * small mat; then the size nearest a room rug (2x3 m), which says more in AR. */
function tryOnSize(sizes) {
  const area = (label) => {
    const m = String(label || "").match(/(\d+(?:[.,]\d+)?)\s*[xх]\s*(\d+(?:[.,]\d+)?)/i);
    return m ? parseFloat(m[1].replace(",", ".")) * parseFloat(m[2].replace(",", ".")) : 0;
  };
  if (!sizes.length) return "";
  if (area(sizes[0].size) >= 1.5) return sizes[0].size;
  const best = [...sizes].sort((a, b) => Math.abs(area(a.size) - 6) - Math.abs(area(b.size) - 6))[0];
  return best.size;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function money(value) {
  const n = Math.round(Number(value) || 0);
  return `${String(n).replace(/\B(?=(\d{3})+(?!\d))/g, " ")} грн`;
}

const ICONS = {
  chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 11.5a8.4 8.4 0 0 1-12.3 7.4L4 20l1.2-4.4A8.5 8.5 0 1 1 21 11.5Z"/><path d="M8.6 11.5h.01M12.2 11.5h.01M15.8 11.5h.01" stroke-width="2.6"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  send: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5.5 11.5 12 5l6.5 6.5"/></svg>',
  expand: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/></svg>',
  shrink: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M20 10h-6V4M4 14h6v6M14 10l7-7M10 14l-7 7"/></svg>',
  reset: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11.5a8 8 0 0 1-11.7 7.1L4 20l1.3-4A8 8 0 1 1 20 11.5Z"/><path d="M12 8.2v6.6M8.7 11.5h6.6"/></svg>',
  left: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 6-6 6 6 6"/></svg>',
  right: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>',
  plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
  check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>',
  rug: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="3" width="14" height="18" rx="1.5"/><rect x="8" y="6" width="8" height="12" rx="1"/><path d="M5 1.5v1.5M9 1.5v1.5M15 1.5v1.5M19 1.5v1.5M5 21v1.5M9 21v1.5M15 21v1.5M19 21v1.5"/></svg>',
  truck: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h11v10H3zM14 9h4l3 3v4h-7"/><circle cx="7" cy="17.5" r="1.8"/><circle cx="17" cy="17.5" r="1.8"/></svg>',
  bag: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M5 8h14l-1 12H6L5 8Z"/><path d="M9 8V6.5a3 3 0 0 1 6 0V8"/></svg>',
  cart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 8h14l-1 12H6L5 8Z"/><path d="M9 8V6.5a3 3 0 0 1 6 0V8"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 7h14M10 7V5h4v2M7 7l1 13h8l1-13"/></svg>',
  cube: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4 7.5v9L12 21l8-4.5v-9L12 3Z"/><path d="M4 7.5 12 12l8-4.5M12 12v9"/></svg>',
  grip: '<svg viewBox="0 0 12 12" fill="currentColor"><circle cx="2" cy="2" r="1.1"/><circle cx="6" cy="2" r="1.1"/><circle cx="2" cy="6" r="1.1"/></svg>',
};

/** Horizontal slider: hidden scrollbar, arrow buttons while there is more to see. */
function makeSlider(className, items) {
  const wrap = el("div", `assistant-slider ${className}`);
  const track = el("div", "assistant-slider-track");
  items.forEach((item) => track.appendChild(item));
  const prev = el("button", "assistant-slider-arrow is-prev");
  const next = el("button", "assistant-slider-arrow is-next");
  prev.type = next.type = "button";
  prev.innerHTML = ICONS.left;
  next.innerHTML = ICONS.right;
  prev.setAttribute("aria-label", "Назад");
  next.setAttribute("aria-label", "Далі");
  prev.tabIndex = next.tabIndex = -1;
  const sync = () => {
    const max = track.scrollWidth - track.clientWidth;
    wrap.classList.toggle("can-prev", track.scrollLeft > 4);
    wrap.classList.toggle("can-next", track.scrollLeft < max - 4);
  };
  const step = (dir) => track.scrollBy({ left: dir * Math.max(160, track.clientWidth * 0.8), behavior: reduceMotion() ? "auto" : "smooth" });
  prev.addEventListener("click", () => step(-1));
  next.addEventListener("click", () => step(1));
  track.addEventListener("scroll", sync, { passive: true });
  // Mouse wheel scrolls the row sideways on desktop.
  track.addEventListener(
    "wheel",
    (e) => {
      if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && track.scrollWidth > track.clientWidth) {
        const before = track.scrollLeft;
        track.scrollLeft += e.deltaY;
        if (track.scrollLeft !== before) e.preventDefault();
      }
    },
    { passive: false }
  );
  // Drag with the mouse like a regular slider (touch scrolls natively).
  let drag = null;
  track.addEventListener("pointerdown", (e) => {
    if (e.pointerType !== "mouse" || e.button !== 0 || track.scrollWidth <= track.clientWidth) return;
    drag = { x: e.clientX, left: track.scrollLeft, moved: false, id: e.pointerId, lastX: e.clientX, lastT: performance.now(), v: 0 };
  });
  track.addEventListener("pointermove", (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x;
    if (!drag.moved && Math.abs(dx) > 5) {
      drag.moved = true;
      track.setPointerCapture(e.pointerId);
      wrap.classList.add("is-dragging");
    }
    if (!drag.moved) return;
    const now = performance.now();
    drag.v = (e.clientX - drag.lastX) / Math.max(1, now - drag.lastT);
    drag.lastX = e.clientX;
    drag.lastT = now;
    track.scrollLeft = drag.left - dx;
  });
  const endDrag = (e) => {
    if (!drag) return;
    const moved = drag.moved;
    const velocity = drag.v;
    drag = null;
    if (!moved) return;
    wrap.classList.remove("is-dragging");
    // Free scroll: the row stays exactly where it was let go.
    void velocity;
    // The click that ends a drag must not open a card or add a size.
    const block = (ev) => {
      ev.stopPropagation();
      ev.preventDefault();
    };
    track.addEventListener("click", block, { capture: true, once: true });
    setTimeout(() => track.removeEventListener("click", block, { capture: true }), 50);
  };
  track.addEventListener("pointerup", endDrag);
  track.addEventListener("pointercancel", endDrag);
  track.addEventListener("dragstart", (e) => e.preventDefault());
  if (window.ResizeObserver) new ResizeObserver(sync).observe(track);
  requestAnimationFrame(sync);
  track.querySelectorAll("img").forEach((img) => img.addEventListener("load", sync, { once: true }));
  wrap.append(prev, track, next);
  return wrap;
}

function rugImage(src, alt, className) {
  const box = el("span", className);
  if (src) {
    const img = el("img");
    img.src = src;
    img.alt = alt || "";
    img.loading = "lazy";
    img.decoding = "async";
    img.addEventListener("load", () => box.classList.add("is-loaded"), { once: true });
    img.addEventListener("error", () => box.classList.add("is-broken"), { once: true });
    box.appendChild(img);
  } else {
    box.classList.add("is-broken");
  }
  return box;
}

class AssistantWidget {
  constructor() {
    this.conversationId = local.get(KEYS.conv);
    this.messages = [];
    this.pendingToken = null;
    this.orderNumber = null;
    this.busy = false;
    this.loaded = false;
    this.open = false;
    this.expanded = false;
    this.picker = null; // "categories" | null
    this.categories = null;
    this.cooldownUntil = 0;
    this.renderedCount = 0;
    this.recovery = null;
    this.cart = null;
    this.build();
    this.bindSync();
    this.scheduleTeaser();
    this.reopenAfterNavigation();
  }

  /** The chat was open on the previous page (a link in it was clicked): open it again. */
  reopenAfterNavigation() {
    const state = session.get(KEYS.open);
    if (!state || isPhone()) return;
    this.root.classList.add("no-intro");
    if (state === "expanded") this.toggleExpand(true);
    this.show();
    setTimeout(() => this.root.classList.remove("no-intro"), 600);
  }

  // ── DOM ──
  build() {
    const root = el("div", "assistant-widget");
    root.innerHTML = `
      <section class="assistant-panel" id="mrc-assistant" role="dialog" aria-modal="false" aria-labelledby="mrc-assistant-title" hidden>
        <button type="button" class="assistant-resize" aria-label="Змінити розмір вікна" title="Потягніть, щоб змінити розмір. Подвійний клік: звичайний розмір">${ICONS.grip}</button>
        <button type="button" class="assistant-move" aria-label="Перемістити вікно" title="Потягніть, щоб перемістити. Подвійний клік: повернути в кут"><span></span></button>
        <header class="assistant-header">
          <span class="assistant-avatar" aria-hidden="true"><span>mr</span><i class="assistant-online"></i></span>
          <div class="assistant-header-text">
            <p class="assistant-title" id="mrc-assistant-title">Помічник mr.Carpet</p>
            <p class="assistant-status">Онлайн · підберу килим і оформлю замовлення</p>
          </div>
          <div class="assistant-header-actions">
            <button type="button" class="assistant-icon-btn assistant-cart-btn" aria-label="Кошик" title="Кошик" aria-expanded="false">${ICONS.cart}<span class="assistant-cart-count" hidden>0</span></button>
            <button type="button" class="assistant-icon-btn assistant-reset" aria-label="Нова розмова" title="Нова розмова">${ICONS.reset}</button>
            <button type="button" class="assistant-icon-btn assistant-expand" aria-label="Розгорнути" title="Розгорнути">${ICONS.expand}</button>
            <button type="button" class="assistant-icon-btn assistant-close" aria-label="Закрити чат" title="Закрити">${ICONS.close}</button>
          </div>
        </header>
        <div class="assistant-cart-panel" hidden></div>
        <div class="assistant-body">
          <div class="assistant-log" role="log" aria-live="polite"></div>
          <button type="button" class="assistant-latest" hidden>Нові повідомлення ↓</button>
        </div>
        <div class="assistant-quickbar" hidden></div>
        <div class="assistant-picker" hidden></div>
        <form class="assistant-composer">
          <div class="assistant-field">
            <textarea rows="1" maxlength="${LIMIT}" placeholder="Напишіть питання…" aria-label="Ваше повідомлення" enterkeyhint="send"></textarea>
            <button type="submit" class="assistant-send" aria-label="Надіслати" disabled>${ICONS.send}</button>
          </div>
        </form>
      </section>
      <div class="assistant-teaser" hidden>
        <button type="button" class="assistant-teaser-text">Привіт! Допомогти підібрати килим? 👋</button>
        <button type="button" class="assistant-teaser-close" aria-label="Сховати">${ICONS.close}</button>
      </div>
      <button type="button" class="assistant-launcher" aria-controls="mrc-assistant" aria-expanded="false" aria-label="Відкрити чат з помічником">
        <span class="assistant-launcher-icon">${ICONS.chat}</span>
        <span class="assistant-launcher-label">Запитати</span>
        <span class="assistant-unread" hidden>1</span>
      </button>`;
    document.body.appendChild(root);

    const $ = (s) => root.querySelector(s);
    this.root = root;
    this.panel = $(".assistant-panel");
    this.log = $(".assistant-log");
    this.latestBtn = $(".assistant-latest");
    this.pickerBox = $(".assistant-picker");
    this.quickBar = $(".assistant-quickbar");
    this.form = $(".assistant-composer");
    this.input = $("textarea");
    this.sendBtn = $(".assistant-send");
    this.launcher = $(".assistant-launcher");
    this.unread = $(".assistant-unread");
    this.expandBtn = $(".assistant-expand");
    this.teaser = $(".assistant-teaser");
    this.cartBtn = $(".assistant-cart-btn");
    this.cartCount = $(".assistant-cart-count");
    this.cartPanel = $(".assistant-cart-panel");
    this.cartBtn.addEventListener("click", () => this.toggleCart());
    if (window.matchMedia("(hover: hover)").matches) {
      let leaveTimer = null;
      const enter = () => {
        clearTimeout(leaveTimer);
        this.toggleCart(true);
      };
      const leave = () => {
        leaveTimer = setTimeout(() => this.toggleCart(false), 280);
      };
      this.cartBtn.addEventListener("mouseenter", enter);
      this.cartBtn.addEventListener("mouseleave", leave);
      this.cartPanel.addEventListener("mouseenter", enter);
      this.cartPanel.addEventListener("mouseleave", leave);
    }

    this.input.value = local.get(KEYS.draft) || "";
    this.launcher.addEventListener("click", () => (this.open ? this.close() : this.show()));
    $(".assistant-close").addEventListener("click", () => this.close());
    $(".assistant-reset").addEventListener("click", () => this.reset());
    this.expandBtn.addEventListener("click", () => this.toggleExpand());
    this.form.addEventListener("submit", (e) => {
      e.preventDefault();
      this.send(this.input.value, { fromInput: true });
    });
    this.input.addEventListener("input", () => {
      local.set(KEYS.draft, this.input.value || null);
      this.autosize();
      this.syncSend();
    });
    this.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        this.send(this.input.value, { fromInput: true });
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || !this.open) return;
      if (this.expanded) this.toggleExpand(false);
      else this.close();
    });
    this.root.addEventListener("click", (e) => {
      // A click on the dimmed page (the root's ::before) collapses the big window.
      if (e.target === this.root && this.expanded) {
        this.toggleExpand(false);
        return;
      }
      this.onClick(e);
    });
    this.log.addEventListener("scroll", () => {
      if (this.nearBottom()) this.latestBtn.hidden = true;
    }, { passive: true });
    this.latestBtn.addEventListener("click", () => this.scrollToBottom(true));
    $(".assistant-teaser-text").addEventListener("click", () => {
      this.hideTeaser(true);
      this.show();
    });
    $(".assistant-teaser-close").addEventListener("click", () => this.hideTeaser(true));
    this.bindResize($(".assistant-resize"));
    this.bindMove($(".assistant-move"));
    this.applyPos(local.json(KEYS.pos));
    let refit = 0;
    window.addEventListener("resize", () => {
      this.applyPos(this.pos, true);
      this.fitToScreen();
      // висота панелі анімується 0,4 с за новим вікном: ще раз, коли вона встала
      clearTimeout(refit);
      refit = setTimeout(() => {
        this.applyPos(this.pos, true);
        this.fitToScreen();
      }, 450);
    });
    this.applySize(local.json(KEYS.size));
    this.autosize();
  }

  // ── open / close (animated) ──
  async show() {
    if (this.open) return;
    this.open = true;
    this.hideTeaser(false);
    this.panel.hidden = false;
    this.root.classList.add("is-open", "was-opened");
    this.root.classList.remove("is-closing");
    document.body.classList.add("assistant-open");
    this.launcher.setAttribute("aria-expanded", "true");
    this.unread.hidden = true;
    session.set(KEYS.open, this.expanded ? "expanded" : "1");
    this.loadCart();
    trackEvent("assistant_open", { page_type: window.__mrPageType || "" });
    if (!this.loaded) {
      this.loaded = true;
      this.renderedCount = 0;
      // Skeleton, not the welcome screen, while an existing chat loads.
      if (this.conversationId) this.restoring = true;
      this.render();
      await this.restore();
    }
    this.render();
    this.scrollToBottom(false);
    if (!isPhone()) setTimeout(() => this.input.focus({ preventScroll: true }), 120);
    // після анімації відкриття: збережений розмір чи місце могли вивести шапку за екран
    setTimeout(() => this.fitToScreen(), 550);
  }

  close() {
    if (!this.open) return;
    this.open = false;
    session.set(KEYS.open, null);
    this.toggleCart(false);
    this.launcher.setAttribute("aria-expanded", "false");
    document.body.classList.remove("assistant-open");
    const done = () => {
      if (this.open) return;
      this.panel.hidden = true;
      this.root.classList.remove("is-open", "is-closing");
    };
    if (reduceMotion()) return done();
    this.root.classList.add("is-closing");
    setTimeout(done, 230);
  }

  toggleExpand(force) {
    this.expanded = typeof force === "boolean" ? force : !this.expanded;
    this.root.classList.toggle("is-expanded", this.expanded);
    if (this.open) session.set(KEYS.open, this.expanded ? "expanded" : "1");
    this.expandBtn.innerHTML = this.expanded ? ICONS.shrink : ICONS.expand;
    this.expandBtn.setAttribute("aria-label", this.expanded ? "Згорнути" : "Розгорнути");
    this.expandBtn.title = this.expanded ? "Згорнути" : "Розгорнути";
    setTimeout(() => this.scrollToBottom(false), 320);
  }

  // ── resize from the top-left corner (the window sits bottom-right) ──
  bindResize(handle) {
    let start = null;
    const move = (e) => {
      if (!start) return;
      // Панель тягнеться вліво-вгору від нижнього правого кута: не далі, ніж 8 px до краю екрана,
      // інакше шапка з кнопками «перемістити» й «закрити» виїжджає за екран.
      const maxW = Math.min(window.innerWidth - 48, start.right - 8);
      const maxH = Math.min(window.innerHeight - 48, start.bottom - 8);
      const w = Math.min(maxW, Math.max(MIN_W, start.w + (start.x - e.clientX)));
      const h = Math.min(maxH, Math.max(MIN_H, start.h + (start.y - e.clientY)));
      start.last = { w: Math.round(w), h: Math.round(h) };
      this.applySize(start.last);
    };
    const up = () => {
      if (!start) return;
      const last = start.last;
      start = null;
      this.root.classList.remove("is-resizing");
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      if (last) local.set(KEYS.size, JSON.stringify(last));
      this.fitToScreen();
    };
    handle.addEventListener("pointerdown", (e) => {
      if (isPhone() || this.expanded) return;
      e.preventDefault();
      const r = this.panel.getBoundingClientRect();
      start = { x: e.clientX, y: e.clientY, w: r.width, h: r.height, right: r.right, bottom: r.bottom };
      this.root.classList.add("is-resizing");
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
    });
    handle.addEventListener("dblclick", () => {
      local.set(KEYS.size, null);
      this.applySize(null);
    });
  }

  // ── move the window anywhere on the screen (the launcher stays in its corner) ──
  bindMove(handle) {
    let start = null;
    const move = (e) => {
      if (!start) return;
      const dx = Math.min(start.maxDx, Math.max(start.minDx, e.clientX - start.x));
      const dy = Math.min(start.maxDy, Math.max(start.minDy, e.clientY - start.y));
      this.applyPos({ x: start.px + dx, y: start.py + dy });
    };
    const up = () => {
      if (!start) return;
      start = null;
      this.root.classList.remove("is-moving");
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      local.set(KEYS.pos, this.pos ? JSON.stringify(this.pos) : null);
      this.fitToScreen();
    };
    handle.addEventListener("pointerdown", (e) => {
      if (isPhone() || this.expanded || e.button !== 0) return;
      e.preventDefault();
      const r = this.panel.getBoundingClientRect();
      const pos = this.pos || { x: 0, y: 0 };
      const m = 8;
      start = {
        x: e.clientX,
        y: e.clientY,
        px: pos.x,
        py: pos.y,
        minDx: m - r.left,
        maxDx: window.innerWidth - m - r.right,
        minDy: m - r.top,
        maxDy: window.innerHeight - m - r.bottom,
      };
      this.root.classList.add("is-moving");
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
    });
    handle.addEventListener("dblclick", () => {
      local.set(KEYS.pos, null);
      this.applyPos(null);
    });
  }

  /** Offset of the panel from its corner; kept inside the screen. */
  applyPos(pos, clamp) {
    this.pos = pos && (pos.x || pos.y) ? { x: Math.round(pos.x), y: Math.round(pos.y) } : null;
    if (!this.pos || isPhone()) {
      this.panel.style.removeProperty("translate");
      return;
    }
    if (clamp && !this.panel.hidden) {
      this.panel.style.removeProperty("translate");
      const r = this.panel.getBoundingClientRect();
      // зсув лише вгору-вліво від кута (≤ 0): панель ніколи не опускається нижче свого кута й не виїжджає за низ екрана
      this.pos.x = Math.min(0, Math.max(8 - r.left, this.pos.x));
      this.pos.y = Math.min(0, Math.max(8 - r.top, this.pos.y));
    }
    this.panel.style.translate = `${this.pos.x}px ${this.pos.y}px`;
  }

  /**
   * Шапка й лівий край панелі завжди на екрані (не ховаються за адресний рядок). Якщо панель таки вилізла
   * (збережений розмір чи місце, менше вікно браузера), вона спершу сама опускається вниз і вправо до свого кута,
   * а стискається лише тоді, коли опускатись уже нікуди. Нові місце й розмір запам'ятовуються.
   */
  fitToScreen() {
    if (this.panel.hidden || isPhone() || this.expanded) return;
    const m = 8;
    let r = this.panel.getBoundingClientRect();
    if (r.top >= m && r.left >= m) return;
    if (this.pos) {
      const x = Math.min(0, this.pos.x + Math.max(0, m - r.left));
      const y = Math.min(0, this.pos.y + Math.max(0, m - r.top));
      this.applyPos({ x, y });
      local.set(KEYS.pos, this.pos ? JSON.stringify(this.pos) : null);
      r = this.panel.getBoundingClientRect();
    }
    const overTop = m - r.top;
    const overLeft = m - r.left;
    if (overTop <= 0 && overLeft <= 0) return;
    const size = {
      w: Math.max(MIN_W, Math.round(r.width - Math.max(0, overLeft))),
      h: Math.max(MIN_H, Math.round(r.height - Math.max(0, overTop))),
    };
    this.applySize(size);
    local.set(KEYS.size, JSON.stringify(size));
  }

  applySize(size) {
    if (size && size.w && size.h) {
      this.panel.style.setProperty("--assistant-w", `${size.w}px`);
      this.panel.style.setProperty("--assistant-h", `${size.h}px`);
    } else {
      this.panel.style.removeProperty("--assistant-w");
      this.panel.style.removeProperty("--assistant-h");
    }
  }

  // ── teaser bubble near the launcher, once per visit ──
  scheduleTeaser() {
    let seen = null;
    try {
      seen = window.sessionStorage.getItem(KEYS.teaser);
    } catch (e) {
      seen = "1";
    }
    if (seen || local.get(KEYS.conv) || /\/(checkout|success|payment)\//.test(window.location.pathname)) return;
    this.teaserTimer = setTimeout(() => {
      if (this.open) return;
      this.teaser.hidden = false;
      requestAnimationFrame(() => this.teaser.classList.add("is-visible"));
    }, 9000);
  }

  hideTeaser(remember) {
    clearTimeout(this.teaserTimer);
    if (remember) {
      try {
        window.sessionStorage.setItem(KEYS.teaser, "1");
      } catch (e) {
        /* ignore */
      }
    }
    if (this.teaser.hidden) return;
    this.teaser.classList.remove("is-visible");
    setTimeout(() => {
      this.teaser.hidden = true;
    }, 250);
  }

  // ── sync between tabs ──
  broadcast() {
    local.set(KEYS.sync, JSON.stringify({ conv: this.conversationId, tab: TAB_ID, ts: Date.now() }));
  }

  bindSync() {
    // The cart changed on the site itself (product page, cart page, other tab):
    // refresh the chat's cart count and panel.
    let cartTimer = null;
    const cartChanged = () => {
      clearTimeout(cartTimer);
      cartTimer = setTimeout(() => this.loadCart(), 150);
    };
    window.addEventListener("mrc:cart-changed", cartChanged);
    window.addEventListener("storage", (e) => {
      if (e.key === "mrc_cart_changed") cartChanged();
    });
    window.addEventListener("storage", async (e) => {
      if (e.key !== KEYS.sync || !e.newValue) return;
      let info = null;
      try {
        info = JSON.parse(e.newValue);
      } catch (err) {
        return;
      }
      if (!info || info.tab === TAB_ID) return;
      if (this.open) this.loadCart();
      this.conversationId = info.conv || null;
      if (!this.conversationId) {
        this.recovery = null;
        this.messages = [];
        this.pendingToken = null;
        this.orderNumber = null;
        this.renderedCount = 0;
        if (this.open) this.render();
        return;
      }
      if (this.open && !this.busy) {
        await this.restore();
        this.render();
        this.scrollToBottom(true);
      } else {
        this.loaded = false; // reload the history next time the chat opens
        if (!this.open) this.unread.hidden = false;
      }
    });
  }

  // ── data ──
  async restore() {
    if (!this.conversationId) return;
    this.restoring = true;
    try {
      const { data } = await api.get(`/conversations/${encodeURIComponent(this.conversationId)}/`);
      this.messages = data.messages || [];
      this.pendingToken = data.pending_token || null;
      this.orderNumber = data.order_number || null;
      this.renderedCount = this.messages.length; // history appears without the entry animation
      this.checkInflight();
    } catch (error) {
      if (error?.response?.status === 404) {
        this.conversationId = null;
        local.set(KEYS.conv, null);
        this.messages = [];
      } else {
        this.error = "Не вдалося завантажити розмову. Перевірте інтернет.";
      }
    } finally {
      this.restoring = false;
    }
  }

  /** A message sent right before the page closed: did its reply arrive? */
  checkInflight() {
    const inflight = local.json(KEYS.inflight);
    if (!inflight || Date.now() - inflight.ts > 30 * 60 * 1000) {
      local.set(KEYS.inflight, null);
      return;
    }
    if (inflight.conv && inflight.conv !== this.conversationId) return;
    const users = this.messages.filter((m) => m.role === "user");
    const last = users[users.length - 1];
    const answered = last && last.content === inflight.text && this.messages[this.messages.length - 1].role !== "user";
    if (answered) {
      local.set(KEYS.inflight, null);
      this.recovery = null;
    } else if (!this.busy) {
      this.recovery = inflight;
    }
  }

  async loadCategories() {
    if (this.categories) return this.categories;
    try {
      const { data } = await api.get("/config/");
      this.categories = data.categories || [];
    } catch (e) {
      this.categories = [];
    }
    return this.categories;
  }

  async send(raw, opts = {}) {
    const text = String(raw || "").trim().slice(0, LIMIT);
    if (!text || this.busy || Date.now() < this.cooldownUntil) return;
    this.busy = true;
    this.error = null;
    this.recovery = null;
    if (text === PICK_RUG) this.openPicker();
    else if (!opts.keepPicker) this.closePicker();
    this.messages.push({ id: `local-${Date.now()}`, role: "user", content: text });
    // A tapped chip or tile keeps whatever the buyer was typing.
    if (opts.fromInput) {
      this.input.value = "";
      local.set(KEYS.draft, null);
      this.autosize();
    }
    local.set(KEYS.inflight, JSON.stringify({ text, conv: this.conversationId, ts: Date.now() }));
    this.render();
    this.scrollToBottom(true);
    this.startThinking();
    trackEvent("assistant_message", { page_type: window.__mrPageType || "" });

    try {
      const { data } = await api.post("/message/", {
        message: text,
        page: {
          path: window.location.pathname,
          device: window.matchMedia("(pointer: coarse) and (max-width: 1024px)").matches ? "phone" : "desktop",
        },
        ...(this.conversationId ? { conversation_id: this.conversationId } : {}),
      });
      this.conversationId = data.conversation_id;
      local.set(KEYS.conv, data.conversation_id);
      local.set(KEYS.inflight, null);
      this.pendingToken = data.pending_token || null;
      this.orderNumber = data.order_number || null;
      const reply = data.message || {};
      this.messages.push(reply);
      if (reply.cart_changed) {
        this.refreshCart();
        this.loadCart();
      }
      (reply.cart_events || []).forEach((ev) => {
        if (ev.event === "add_to_cart" && ev.item) {
          trackEcommerce("add_to_cart", {
            currency: CURRENCY,
            value: (Number(ev.item.price) || 0) * (Number(ev.item.quantity) || 1),
            items: [ev.item],
          });
        }
      });
      if (!this.open) this.unread.hidden = false;
      this.broadcast();
    } catch (error) {
      const status = error?.response?.status;
      const retry = Number(error?.response?.headers?.["retry-after"]) || 0;
      if (status === 429 && retry) {
        this.cooldownUntil = Date.now() + retry * 1000;
        setTimeout(() => this.syncSend(), retry * 1000 + 50);
      }
      if (status) local.set(KEYS.inflight, null); // the server answered: nothing to recover
      this.error =
        error?.response?.data?.error ||
        (navigator.onLine === false
          ? "Немає інтернету. Перевірте з'єднання і спробуйте ще раз."
          : "Не вдалося надіслати. Спробуйте ще раз або подзвоніть нам: +380 96 398 88 75.");
      // Give the text back so nothing typed is lost.
      const last = this.messages[this.messages.length - 1];
      if (last && last.role === "user" && String(last.id).startsWith("local-")) {
        this.messages.pop();
        this.renderedCount = Math.min(this.renderedCount, this.messages.length);
        if (!this.input.value.trim()) {
          this.input.value = text;
          local.set(KEYS.draft, text);
          this.autosize();
        }
      }
    } finally {
      this.busy = false;
      this.stopThinking();
      this.render();
      this.scrollToBottom(true);
      if (!isPhone() && this.open) this.input.focus({ preventScroll: true });
    }
  }

  startThinking() {
    let i = 0;
    this.thinkingText = THINKING[0];
    clearInterval(this.thinkingTimer);
    this.thinkingTimer = setInterval(() => {
      i = (i + 1) % THINKING.length;
      this.thinkingText = THINKING[i];
      const label = this.log.querySelector(".assistant-typing-label");
      if (label) {
        label.classList.remove("is-swap");
        void label.offsetWidth;
        label.textContent = this.thinkingText;
        label.classList.add("is-swap");
      }
    }, 2600);
  }

  stopThinking() {
    clearInterval(this.thinkingTimer);
  }

  async refreshCart() {
    try {
      const { data } = await request("GET", "/api/cart-products/");
      const count = (data || []).reduce((sum, row) => sum + (Number(row.quantity) || 0), 0);
      updateCountBadge(".header_bottom_panel_cart", count);
      window.cartProductsCount = (data || []).length;
    } catch (e) {
      /* the badge catches up on the next page */
    }
  }

  reset() {
    if (this.busy) return;
    this.conversationId = null;
    local.set(KEYS.conv, null);
    local.set(KEYS.inflight, null);
    this.messages = [];
    this.pendingToken = null;
    this.orderNumber = null;
    this.error = null;
    this.recovery = null;
    this.renderedCount = 0;
    this.closePicker();
    this.broadcast();
    this.render();
    this.input.focus({ preventScroll: true });
  }

  // ── clicks ──
  onClick(event) {
    const t = event.target;
    const pick = t.closest("[data-send]");
    if (pick && pick.dataset.send === SHOW_CART) {
      this.toggleCart(true);
      return;
    }
    if (pick) {
      this.send(pick.dataset.send, { keepPicker: pick.dataset.keepPicker === "1" });
      return;
    }
    if (t.closest("[data-picker-close]")) {
      this.closePicker();
      return;
    }
    const confirmBtn = t.closest("[data-order-confirm]");
    if (confirmBtn) {
      this.confirmOrder(confirmBtn);
      return;
    }
    if (t.closest("[data-order-edit]")) {
      this.input.value = "Хочу змінити в замовленні: ";
      this.autosize();
      this.syncSend();
      this.input.focus();
      return;
    }
    const sizeBtn = t.closest("[data-add-size]");
    if (sizeBtn) {
      this.addSize(sizeBtn);
      return;
    }
    const tryOn = t.closest("[data-try-on]");
    if (tryOn) {
      this.tryOn(tryOn.dataset);
      return;
    }
    const removeBtn = t.closest("[data-remove-size]");
    if (removeBtn) {
      this.removeSize(removeBtn);
      return;
    }
    if (t.closest("[data-cart-order]")) {
      this.toggleCart(false);
      this.send("Оформити замовлення");
    }
    if (t.closest("[data-recover-send]") && this.recovery) {
      const text = this.recovery.text;
      local.set(KEYS.inflight, null);
      this.recovery = null;
      this.send(text);
      return;
    }
    if (t.closest("[data-recover-drop]")) {
      local.set(KEYS.inflight, null);
      this.recovery = null;
      this.render();
    }
  }

  async openPicker() {
    this.picker = "categories";
    this.renderPicker();
    this.renderQuickBar();
    await this.loadCategories();
    if (this.picker !== "categories") return;
    if (!this.categories.length) this.closePicker();
    else this.renderPicker();
  }

  closePicker() {
    if (!this.picker) return;
    this.picker = null;
    this.renderPicker();
    this.renderQuickBar();
  }

  async confirmOrder(button) {
    const card = button.closest(".assistant-order");
    const order = this.findOrder(button.dataset.orderConfirm);
    if (!order || this.busy) return;
    this.busy = true;
    button.disabled = true;
    button.classList.add("is-loading");
    button.textContent = "Оформлюємо…";
    const errorBox = card.querySelector(".assistant-order-error");
    errorBox.textContent = "";
    try {
      const { data } = await request("POST", "/api/create-order/", {
        name: order.name,
        surname: order.surname || order.name,
        email: order.email || "",
        phone: order.phone,
        city: order.city,
        address: order.address,
        payment_type: order.payment_type,
        message: order.comment ? `Оформлено через чат-бот. ${order.comment}` : "Оформлено через чат-бот.",
      });
      const number = data?.order_number;
      trackEvent("assistant_order", { payment_type: order.payment_type });
      try {
        const placed = await api.post(`/conversations/${encodeURIComponent(this.conversationId)}/order-placed/`, {
          token: order.token,
          order_number: number,
        });
        if (placed.data?.message) this.messages.push(placed.data.message);
      } catch (e) {
        /* the order exists; the chat note is a nicety */
      }
      this.pendingToken = null;
      this.orderNumber = number;
      this.busy = false;
      this.render();
      this.scrollToBottom(true);
      this.broadcast();
      updateCountBadge(".header_bottom_panel_cart", 0);
      const redirect = data?.redirect_url || (order.payment_type === "liqpay" ? "/payment/" : "/success/");
      setTimeout(() => {
        window.location.href = redirect;
      }, 2200);
    } catch (error) {
      this.busy = false;
      button.disabled = false;
      button.classList.remove("is-loading");
      button.textContent = "Підтвердити замовлення";
      const data = error?.response?.data || {};
      const firstField = Object.keys(data).find((k) => Array.isArray(data[k]));
      errorBox.textContent =
        data.message ||
        data.error ||
        (firstField ? `${firstField}: ${data[firstField][0]}` : "") ||
        "Не вдалося оформити. Спробуйте ще раз або подзвоніть нам.";
    }
  }

  findOrder(token) {
    for (let i = this.messages.length - 1; i >= 0; i -= 1) {
      const order = this.messages[i].order;
      if (order && order.token === token) return order;
    }
    return null;
  }

  // ── cart in the chat ──
  async loadCart() {
    try {
      const { data } = await api.get("/cart/");
      this.setCart(data);
    } catch (e) {
      /* the panel shows what it had */
    }
  }

  setCart(data) {
    this.cart = data;
    const count = Number(data?.count) || 0;
    this.cartCount.textContent = count;
    this.cartCount.hidden = count === 0;
    this.cartBtn.classList.remove("is-bump");
    void this.cartBtn.offsetWidth;
    if (count) this.cartBtn.classList.add("is-bump");
    updateCountBadge(".header_bottom_panel_cart", count);
    window.cartProductsCount = (data?.items || []).length;
    if (!this.cartPanel.hidden) this.renderCart();
  }

  toggleCart(force) {
    const open = typeof force === "boolean" ? force : this.cartPanel.hidden;
    if (open === !this.cartPanel.hidden) return;
    this.cartBtn.setAttribute("aria-expanded", String(open));
    this.cartBtn.classList.toggle("is-active", open);
    if (open) {
      this.renderCart();
      this.cartPanel.hidden = false;
      requestAnimationFrame(() => this.cartPanel.classList.add("is-visible"));
      if (!this.cart) this.loadCart();
    } else {
      this.cartPanel.classList.remove("is-visible");
      setTimeout(() => {
        if (!this.cartPanel.classList.contains("is-visible")) this.cartPanel.hidden = true;
      }, 220);
    }
  }

  renderCart() {
    const box = this.cartPanel;
    box.textContent = "";
    const items = this.cart?.items || [];
    const head = el("div", "assistant-cart-head");
    head.appendChild(el("span", "assistant-cart-title", "Ваш кошик"));
    if (items.length) head.appendChild(el("span", "assistant-cart-sum", money(this.cart.total)));
    box.appendChild(head);
    if (!this.cart) {
      box.appendChild(el("p", "assistant-cart-empty", "Завантажую…"));
      return;
    }
    if (!items.length) {
      box.appendChild(el("p", "assistant-cart-empty", "Поки порожньо. Оберіть розмір у картці товару, і він зʼявиться тут."));
      return;
    }
    const list = el("ul", "assistant-cart-items");
    items.forEach((item) => {
      const li = el("li", "assistant-cart-item");
      const link = el("a", "assistant-cart-link");
      link.href = item.url || "#";
      link.appendChild(rugImage(item.image, item.title, "assistant-cart-img"));
      const info = el("span", "assistant-cart-info");
      info.appendChild(el("span", "assistant-cart-name", item.title));
      info.appendChild(el("span", "assistant-cart-meta", `${item.size}${item.quantity > 1 ? ` × ${item.quantity}` : ""} · ${money(item.line_total)}`));
      link.appendChild(info);
      li.appendChild(link);
      const remove = el("button", "assistant-cart-remove");
      remove.type = "button";
      remove.dataset.removeSize = item.size_id;
      remove.setAttribute("aria-label", `Прибрати ${item.title}`);
      remove.title = "Прибрати з кошика";
      remove.innerHTML = ICONS.trash;
      li.appendChild(remove);
      list.appendChild(li);
    });
    box.appendChild(list);
    box.appendChild(
      el(
        "p",
        "assistant-cart-note",
        this.cart.free_delivery
          ? "Доставка безкоштовна"
          : this.cart.to_free_delivery
          ? `До безкоштовної доставки ще ${money(this.cart.to_free_delivery)}`
          : ""
      )
    );
    const actions = el("div", "assistant-cart-actions");
    const order = el("button", "assistant-cart-primary", "Оформити в чаті");
    order.type = "button";
    order.dataset.cartOrder = "1";
    const checkout = el("a", "assistant-cart-secondary", "На сторінку оформлення");
    checkout.href = "/checkout/";
    actions.append(order, checkout);
    box.appendChild(actions);
  }

  async addSize(button) {
    if (button.disabled) return;
    button.disabled = true;
    button.classList.add("is-loading");
    try {
      const { data } = await api.post("/cart/", { action: "add", size_id: Number(button.dataset.addSize), quantity: 1 });
      button.classList.remove("is-loading");
      button.classList.add("is-added");
      this.setCart(data);
      (data.cart_events || []).forEach((ev) => {
        if (ev.event === "add_to_cart" && ev.item) {
          trackEcommerce("add_to_cart", { currency: CURRENCY, value: Number(ev.item.price) || 0, items: [ev.item] });
        }
      });
      this.note(`Додано в кошик: ${button.dataset.title}, ${button.dataset.size}`, true);
      this.broadcast();
      setTimeout(() => {
        button.classList.remove("is-added");
        button.disabled = false;
      }, 1600);
    } catch (error) {
      button.classList.remove("is-loading");
      button.disabled = false;
      const data = error?.response?.data;
      if (data && data.items) this.setCart(data);
      this.note(data?.error || "Не вдалося додати. Спробуйте ще раз.", false);
    }
  }

  async removeSize(button) {
    button.disabled = true;
    try {
      const { data } = await api.post("/cart/", { action: "remove", size_id: Number(button.dataset.removeSize) });
      this.setCart(data);
      this.broadcast();
    } catch (error) {
      button.disabled = false;
    }
  }

  /** A short line in the chat for things done without the bot (a size added). */
  note(text, ok) {
    this.messages.push({ id: `note-${Date.now()}`, role: "note", ok, content: text });
    this.render();
    this.scrollToBottom(true);
  }

  // ── layout helpers ──
  autosize() {
    this.input.style.height = "auto";
    const h = Math.min(this.input.scrollHeight, 132);
    this.input.style.height = `${h}px`;
    this.input.classList.toggle("is-scrolling", this.input.scrollHeight > 132);
  }

  syncSend() {
    this.sendBtn.disabled = this.busy || !this.input.value.trim() || Date.now() < this.cooldownUntil;
  }

  nearBottom() {
    return this.log.scrollHeight - this.log.scrollTop - this.log.clientHeight < 80;
  }

  scrollToBottom(smooth) {
    requestAnimationFrame(() => {
      this.log.scrollTo({ top: this.log.scrollHeight, behavior: smooth && !reduceMotion() ? "smooth" : "auto" });
      this.latestBtn.hidden = true;
    });
  }

  // ── rendering ──
  render() {
    const wasNearBottom = this.nearBottom();
    this.log.textContent = "";
    if (!this.messages.length && !this.restoring) this.log.appendChild(this.renderWelcome());
    if (this.restoring && !this.messages.length) this.log.appendChild(this.renderSkeleton());
    this.messages.forEach((message, index) => {
      const node = this.renderMessage(message, false);
      if (index >= this.renderedCount) node.classList.add("is-new");
      this.log.appendChild(node);
    });
    this.renderedCount = this.messages.length;
    if (this.busy) this.log.appendChild(this.renderTyping());
    if (this.recovery && !this.busy) this.log.appendChild(this.renderRecovery());
    if (this.error) {
      const box = el("div", "assistant-error is-new", this.error);
      box.setAttribute("role", "alert");
      this.log.appendChild(box);
    }
    this.renderQuickBar();
    this.input.disabled = false;
    this.syncSend();
    if (!wasNearBottom && this.messages.length) this.latestBtn.hidden = false;
  }

  renderQuickBar() {
    const bar = this.quickBar;
    const index = this.lastQuickIndex();
    const options = index >= 0 && !this.busy && this.picker !== "categories" ? this.messages[index].quick_replies : [];
    const key = options.join("|");
    if (bar.dataset.key === key) return;
    bar.dataset.key = key;
    bar.textContent = "";
    if (!options.length) {
      bar.classList.remove("is-visible");
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    const chips = options.map((text, i) => {
      const chip = el("button", "assistant-chip");
      chip.type = "button";
      chip.dataset.send = text;
      chip.style.setProperty("--i", i);
      chip.innerHTML = `<span>${escapeHtml(text)}</span>${ICONS.send}`;
      return chip;
    });
    bar.appendChild(makeSlider("assistant-quick", chips));
    requestAnimationFrame(() => bar.classList.add("is-visible"));
  }

  lastQuickIndex() {
    const last = this.messages.length - 1;
    if (last < 0) return -1;
    const m = this.messages[last];
    return m.role === "assistant" && m.quick_replies && m.quick_replies.length ? last : -1;
  }

  renderWelcome() {
    const box = el("div", "assistant-welcome is-new");
    box.appendChild(el("p", "assistant-welcome-title", "Привіт! Я допоможу обрати килим"));
    box.appendChild(
      el("p", "assistant-welcome-text", "Розкажіть про кімнату, розмір чи колір. Підкажу про доставку і можу оформити замовлення прямо тут.")
    );
    const list = el("div", "assistant-suggestions");
    SUGGESTIONS.forEach((s, i) => {
      const btn = el("button", "assistant-suggestion");
      btn.type = "button";
      btn.dataset.send = s.text;
      btn.style.setProperty("--i", i);
      btn.innerHTML = `<span class="assistant-suggestion-icon">${ICONS[s.icon]}</span><span>${escapeHtml(s.text)}</span><span class="assistant-suggestion-arrow">${ICONS.right}</span>`;
      list.appendChild(btn);
    });
    box.appendChild(list);
    return box;
  }

  renderSkeleton() {
    const box = el("div", "assistant-skeleton-wrap");
    box.innerHTML = '<span class="assistant-skeleton is-short"></span><span class="assistant-skeleton"></span><span class="assistant-skeleton is-reply"></span>';
    return box;
  }

  renderTyping() {
    const box = el("div", "assistant-message assistant-message--assistant is-new");
    box.setAttribute("role", "status");
    box.innerHTML = `<div class="assistant-bubble assistant-typing-bubble"><span class="assistant-typing" aria-hidden="true"><i></i><i></i><i></i></span><span class="assistant-typing-label">${escapeHtml(this.thinkingText || THINKING[0])}</span></div>`;
    return box;
  }

  renderRecovery() {
    const box = el("div", "assistant-recovery is-new");
    box.appendChild(el("p", "", `Відповідь на «${this.recovery.text.slice(0, 80)}» не встигла прийти.`));
    const actions = el("div", "assistant-recovery-actions");
    const again = el("button", "assistant-chip is-accent", "Надіслати ще раз");
    again.type = "button";
    again.dataset.recoverSend = "1";
    const drop = el("button", "assistant-chip", "Не треба");
    drop.type = "button";
    drop.dataset.recoverDrop = "1";
    actions.append(again, drop);
    box.appendChild(actions);
    return box;
  }

  renderMessage(message, withQuick) {
    if (message.role === "note") {
      const note = el("div", `assistant-note-line${message.ok ? " is-ok" : " is-error"}`);
      note.innerHTML = `<span class="assistant-note-icon">${message.ok ? ICONS.check : ICONS.close}</span>`;
      note.appendChild(el("span", "", message.content));
      if (message.ok) {
        const show = el("button", "assistant-note-action", "Кошик");
        show.type = "button";
        show.dataset.send = SHOW_CART;
        note.appendChild(show);
      }
      return note;
    }
    const isUser = message.role === "user";
    const wrap = el("div", `assistant-message assistant-message--${isUser ? "user" : "assistant"}`);
    const bubble = el("div", "assistant-bubble");
    if (isUser) bubble.textContent = message.content;
    else bubble.innerHTML = renderMarkdown(message.content);
    wrap.appendChild(bubble);
    if (message.products && message.products.length) wrap.appendChild(this.renderProducts(message.products));
    if (message.order) wrap.appendChild(this.renderOrder(message.order));
    if (message.ar) wrap.appendChild(this.renderAr(message.ar));
    if (withQuick) {
      const chips = message.quick_replies.map((text, i) => {
        const chip = el("button", "assistant-chip", text);
        chip.type = "button";
        chip.dataset.send = text;
        chip.style.setProperty("--i", i);
        return chip;
      });
      wrap.appendChild(makeSlider("assistant-quick", chips));
    }
    return wrap;
  }

  renderProducts(products) {
    const cards = products.map((p, i) => {
      const soldOut = !(p.sizes && p.sizes.length) && p.sold_out && p.sold_out.length;
      const card = el("article", `assistant-product${soldOut ? " is-sold-out" : ""}`);
      card.style.setProperty("--i", i);
      const link = el("a", "assistant-product-link");
      link.href = p.url;
      const img = rugImage(p.image, p.title, "assistant-product-img");
      if (soldOut) img.appendChild(el("span", "assistant-product-badge", "Немає в наявності"));
      link.appendChild(img);
      const info = el("span", "assistant-product-info");
      info.appendChild(el("span", "assistant-product-title", p.title));
      if (p.price_from) info.appendChild(el("span", "assistant-product-price", `від ${money(p.price_from)}`));
      link.appendChild(info);
      card.appendChild(link);
      if (p.sizes && p.sizes.length) {
        card.appendChild(el("span", "assistant-sizes-label", "Додати в кошик:"));
        const sizes = el("div", "assistant-product-sizes");
        p.sizes.slice(0, 4).forEach((s) => {
          const btn = el("button", "assistant-size");
          btn.type = "button";
          btn.title = `Додати в кошик: ${s.size}, ${money(s.price)}`;
          btn.dataset.addSize = s.size_id;
          btn.dataset.size = s.size;
          btn.dataset.title = p.title;
          btn.innerHTML = `<span class="assistant-size-icon">${ICONS.plus}</span><span class="assistant-size-done">${ICONS.check}</span><span class="assistant-size-text"><b>${escapeHtml(s.size)}</b><i>${escapeHtml(money(s.price))}</i></span>`;
          sizes.appendChild(btn);
        });
        card.appendChild(sizes);
      }
      if (soldOut) {
        card.appendChild(el("span", "assistant-sizes-label", "Немає в наявності:"));
        const sizes = el("div", "assistant-product-sizes");
        p.sold_out.slice(0, 3).forEach((s) => {
          const btn = el("button", "assistant-size is-request", `Заявка ${s.size}`);
          btn.type = "button";
          btn.title = "Залишити заявку: менеджер звʼяжеться, коли привезуть";
          btn.dataset.send = `Хочу залишити заявку на ${p.title}, розмір ${s.size}, його зараз немає`;
          sizes.appendChild(btn);
        });
        card.appendChild(sizes);
      }
      // «Приміряти вдома» завжди останнє й притиснуте до низу картки (margin-top: auto у стилях)
      if (p.ar) {
        const tryOn = el("button", "assistant-product-ar");
        tryOn.type = "button";
        tryOn.dataset.tryOn = "1";
        tryOn.dataset.url = p.url;
        tryOn.dataset.title = p.title;
        tryOn.dataset.image = p.image || "";
        tryOn.dataset.size = tryOnSize(p.sizes || []);
        tryOn.innerHTML = `${ICONS.cube}<span>Приміряти вдома</span>`;
        card.appendChild(tryOn);
      }
      return card;
    });
    return makeSlider("assistant-products", cards);
  }

  /** «Приміряти вдома» under a product card: no model call. On a phone it opens
   * the product's try-on window; on a computer it shows the QR code here. */
  tryOn(data) {
    const params = new URLSearchParams({ view3d: "1", ...(data.size ? { size: data.size } : {}) });
    const ar = {
      title: data.title,
      image: data.image,
      size: data.size,
      link_3d: `${data.url}?${params}`,
      link_ar: `${data.url}?${params}&ar=1`,
    };
    trackEvent("assistant_try_on", { page_type: window.__mrPageType || "" });
    if (isPhoneDevice()) {
      window.location.href = ar.link_ar;
      return;
    }
    this.messages.push({ id: `ar-${Date.now()}`, role: "assistant", content: "Наведіть камеру телефона на код, і килим зʼявиться у вашій кімнаті.", ar });
    this.render();
    this.scrollToBottom(true);
  }

  renderAr(ar) {
    const phone = isPhoneDevice();
    const card = el("div", `assistant-ar${phone ? " is-phone" : ""}`);
    const head = el("div", "assistant-ar-head");
    head.appendChild(rugImage(ar.image, ar.title, "assistant-ar-img"));
    const info = el("div", "assistant-ar-info");
    info.appendChild(el("span", "assistant-ar-badge", "3D · AR"));
    info.appendChild(el("p", "assistant-ar-title", "Приміряйте килим у себе вдома"));
    info.appendChild(el("p", "assistant-ar-sub", `${ar.title}${ar.size ? `, ${ar.size}` : ""}`));
    head.appendChild(info);
    card.appendChild(head);
    if (phone) {
      const go = el("a", "assistant-ar-primary", "Відкрити примірку");
      go.href = ar.link_ar;
      card.appendChild(go);
      card.appendChild(
        el("p", "assistant-ar-hint", "Відкриється 3D-килим. Натисніть «Приміряти килим у себе вдома», увімкнеться камера: наведіть її на підлогу.")
      );
    } else {
      const qrBox = el("div", "assistant-ar-qr");
      const qr = el("img");
      qr.width = 132;
      qr.height = 132;
      qr.alt = "QR-код для примірки з телефона";
      qr.src = `https://api.qrserver.com/v1/create-qr-code/?size=264x264&margin=8&data=${encodeURIComponent(
        window.location.origin + ar.link_ar
      )}`;
      qrBox.appendChild(qr);
      qrBox.appendChild(el("p", "", "Наведіть камеру телефона на код: килим зʼявиться у вашій кімнаті в реальному розмірі."));
      card.appendChild(qrBox);
    }
    return card;
  }

  renderOrder(order) {
    const active = order.token && order.token === this.pendingToken;
    const lastOrder = [...this.messages].reverse().find((m) => m.order)?.order;
    const placed = !active && this.orderNumber && lastOrder === order;
    const card = el("div", `assistant-order${active ? "" : " is-stale"}${placed ? " is-placed" : ""}`);
    const head = el("div", "assistant-order-head");
    head.innerHTML = `<span class="assistant-order-icon">${placed ? ICONS.check : ICONS.bag}</span>`;
    head.appendChild(el("p", "assistant-order-title", placed ? `Замовлення №${this.orderNumber} оформлено` : "Перевірте замовлення"));
    card.appendChild(head);
    const list = el("ul", "assistant-order-items");
    (order.items || []).forEach((item) => {
      const li = el("li");
      li.appendChild(el("span", "", `${item.title}, ${item.size}${item.quantity > 1 ? ` × ${item.quantity}` : ""}`));
      li.appendChild(el("strong", "", money(item.line_total)));
      list.appendChild(li);
    });
    card.appendChild(list);
    const rows = [
      ["Доставка", order.free_delivery ? "безкоштовно" : `за тарифами Нової Пошти, від ${order.delivery_from} грн`],
      ["Отримувач", `${order.name} ${order.surname}`],
      ["Телефон", order.phone],
      ["Куди", `${order.city}, ${order.address}`],
      ["Оплата", order.payment_type === "liqpay" ? "карткою онлайн" : "при отриманні"],
    ];
    if (order.email) rows.push(["Email", order.email]);
    if (order.comment) rows.push(["Коментар", order.comment]);
    const dl = el("dl", "assistant-order-details");
    rows.forEach(([k, v]) => {
      dl.appendChild(el("dt", "", k));
      dl.appendChild(el("dd", "", v));
    });
    card.appendChild(dl);
    const total = el("div", "assistant-order-total");
    total.appendChild(el("span", "", "Разом"));
    total.appendChild(el("strong", "", money(order.total)));
    card.appendChild(total);
    const error = el("p", "assistant-order-error");
    error.setAttribute("role", "alert");
    card.appendChild(error);
    if (active) {
      const actions = el("div", "assistant-order-actions");
      const ok = el("button", "assistant-order-confirm", "Підтвердити замовлення");
      ok.type = "button";
      ok.dataset.orderConfirm = order.token;
      const edit = el("button", "assistant-order-edit", "Змінити");
      edit.type = "button";
      edit.dataset.orderEdit = "1";
      actions.append(ok, edit);
      card.appendChild(actions);
    } else if (!placed) {
      card.appendChild(el("p", "assistant-order-stale", "Ця картка вже не активна"));
    }
    return card;
  }

  renderPicker() {
    const box = this.pickerBox;
    box.textContent = "";
    if (this.picker !== "categories") {
      box.classList.remove("is-visible");
      box.hidden = true;
      return;
    }
    box.hidden = false;
    requestAnimationFrame(() => box.classList.add("is-visible"));
    const head = el("div", "assistant-picker-head");
    head.appendChild(el("span", "", "Оберіть, де лежатиме килим"));
    const close = el("button", "assistant-picker-close");
    close.type = "button";
    close.dataset.pickerClose = "1";
    close.setAttribute("aria-label", "Сховати категорії");
    close.innerHTML = ICONS.close;
    head.appendChild(close);
    box.appendChild(head);
    if (!this.categories) {
      const loading = [0, 1, 2, 3].map(() => el("span", "assistant-tile is-skeleton"));
      box.appendChild(makeSlider("assistant-tiles", loading));
      return;
    }
    const tiles = this.categories.map((c, i) => {
      const tile = el("button", "assistant-tile");
      tile.type = "button";
      tile.dataset.send = `Покажи килими з категорії «${c.title}»`;
      tile.style.setProperty("--i", i);
      tile.appendChild(rugImage(c.image, "", "assistant-tile-img"));
      tile.appendChild(el("span", "assistant-tile-label", c.title));
      return tile;
    });
    box.appendChild(makeSlider("assistant-tiles", tiles));
  }
}

function boot() {
  if (window.__mrcAssistant) return;
  window.__mrcAssistant = new AssistantWidget();
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
else boot();
