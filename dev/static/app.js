"use strict";
const $ = (id) => document.getElementById(id);
const suits = {C: "♣", D: "♦", H: "♥", S: "♠"};
const cards = Object.keys(suits).flatMap(s => [..."JQKA"].map(r => r + s));
let game = null;
let chosen = [];
let busy = false;
let actionGeneration = 0;

function card(code, onClick) {
  const el = document.createElement(onClick ? "button" : "span");
  el.className = "card" + ("DH".includes(code[1]) ? " red" : "");
  el.setAttribute("aria-label", code);
  el.append(document.createTextNode(code[0]));
  const symbol = document.createElement("span");
  symbol.className = "suit";
  symbol.textContent = suits[code[1]];
  el.append(symbol);
  if (onClick) { el.type = "button"; el.onclick = onClick; }
  return el;
}

function renderSelection() {
  const playing = game?.status === "playing" && !busy;
  $("chosen").replaceChildren();
  for (let i = 0; i < 5; i++) {
    if (chosen[i]) {
      const el = card(chosen[i], () => { chosen.splice(i, 1); renderSelection(); });
      el.disabled = !playing;
      $("chosen").append(el);
    } else {
      const slot = document.createElement("span");
      slot.className = "slot";
      slot.textContent = i + 1;
      $("chosen").append(slot);
    }
  }
  $("picker").replaceChildren(...cards.map(code => {
    const el = card(code, () => { chosen.push(code); renderSelection(); });
    el.disabled = !playing || chosen.includes(code) || chosen.length === 5;
    return el;
  }));
  $("guess").disabled = !playing || chosen.length !== 5;
  $("clear").disabled = !playing || !chosen.length;
  $("new").disabled = busy;
}

function renderGame() {
  $("game").hidden = false;
  $("new").textContent = "Новая игра";
  $("practice").replaceChildren(...game.practice.map((deck, i) => {
    const row = document.createElement("div"); row.className = "practice-row";
    const label = document.createElement("div"); label.className = "practice-label";
    label.textContent = `РАЗДАЧА 0${i + 1}`;
    const strip = document.createElement("div"); strip.className = "deck";
    strip.append(...deck.map(code => card(code)));
    row.append(label, strip); return row;
  }));
  $("score").textContent = `${game.wins} / ${game.rounds} побед`;
  $("round").textContent = game.round ? `Ваш прогноз · раунд ${game.round}` : "Игра окончена";
  $("reveal").hidden = !game.deck;
  $("actual").replaceChildren(...(game.deck || []).map(code => card(code)));
  $("flag").hidden = !game.flag;
  $("flag").textContent = game.flag || "";
  $("message").textContent = game.status === "won" ? "Дилер снимает шляпу. Ваш приз:"
    : game.status === "lost" ? "Дилер забирает ставку. Попробуйте ещё раз с новым столом."
    : game.wins ? "Точно в цель. Предскажите следующую раздачу." : "Три колоды открыты. Следующий ход за вами.";
  renderSelection();
}

async function requestOnce(path, body, signal) {
  const response = await fetch(path, body === undefined ? {signal, cache: "no-store"} : {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body), signal, cache: "no-store"
  });
  if (response.status === 409 && path === "/api/guess") {
    // The previous attempt may have committed the move before its response
    // was lost. The round guard prevents applying it twice; read its result.
    const current = await requestOnce("/api/state", undefined, signal);
    if (current.wins >= body.round || current.status !== "playing") return current;
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Ошибка сервера");
  return data;
}

async function request(path, body) {
  if (path === "/api/new") {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    body = {...body, request_id: [...bytes].map(x => x.toString(16).padStart(2, "0")).join("")};
  }
  const controller = new AbortController();
  const timers = [];
  const deadline = setTimeout(() => controller.abort(), 8000);
  // A slow network path must not make every move wait several seconds.
  // Start at most two additional attempts if the first has not returned.
  // Starts share request_id; guesses share the expected round number.
  const attempts = [0, 800, 1600].map(delay => new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      requestOnce(path, body, controller.signal).then(resolve, reject);
    }, delay);
    timers.push(timer);
    controller.signal.addEventListener("abort", () => {
      clearTimeout(timer);
      reject(new DOMException("Request cancelled", "AbortError"));
    }, {once: true});
  }));
  try {
    return await Promise.any(attempts);
  } catch (error) {
    const cause = error.errors?.find(item => item.name !== "AbortError");
    throw new Error(cause?.message || "Дилер не ответил. Попробуйте ещё раз.");
  } finally {
    clearTimeout(deadline);
    timers.forEach(clearTimeout);
    controller.abort();
  }
}

async function act(path, body) {
  actionGeneration++;
  busy = true; renderSelection();
  $("message").textContent = path === "/api/new" ? "Дилер готовит стол…" : "Дилер проверяет ваш ход…";
  try {
    game = await request(path, body);
    chosen = [];
    renderGame();
  } catch (error) {
    try {
      game = await request("/api/state");
      chosen = [];
      renderGame();
      $("message").textContent = "Связь восстановлена. Показано текущее состояние стола.";
    } catch (_) {
      game = null;
      $("message").textContent = `Нет связи с дилером: ${error.message} Обновите страницу или начните новую игру.`;
    }
  } finally {
    busy = false; renderSelection();
  }
}

$("new").onclick = () => act("/api/new", {});
$("guess").onclick = () => act("/api/guess", {round: game.round, cards: [...chosen]});
$("clear").onclick = () => { chosen = []; renderSelection(); };
(async () => {
  const generation = actionGeneration;
  renderSelection();
  try {
    // A missing session is normal on the first visit. Do not block the start
    // button while the background restoration waits on a slow network path.
    const restored = await request("/api/state");
    if (generation !== actionGeneration) return;
    game = restored;
    renderGame();
  } catch (_) {
    if (generation === actionGeneration) {
      $("message").textContent = "Стол свободен. Нажмите «Сесть за стол», чтобы начать.";
    }
  } finally {
    if (generation === actionGeneration) renderSelection();
  }
})();
