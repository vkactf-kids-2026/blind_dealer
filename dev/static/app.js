"use strict";
const $ = (id) => document.getElementById(id);
const suits = {C: "♣", D: "♦", H: "♥", S: "♠"};
const cards = Object.keys(suits).flatMap(s => [..."JQKA"].map(r => r + s));
let game = null;
let chosen = [];
let busy = false;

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

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Ошибка сервера");
  return data;
}

async function act(path, body) {
  busy = true; renderSelection();
  try {
    game = await request(path, body);
    chosen = [];
    renderGame();
  } catch (error) {
    $("message").textContent = `Не удалось выполнить ход: ${error.message} Обновите страницу, чтобы проверить состояние стола.`;
  } finally {
    busy = false; renderSelection();
  }
}

$("new").onclick = () => act("/api/new", {});
$("guess").onclick = () => act("/api/guess", {round: game.round, cards: [...chosen]});
$("clear").onclick = () => { chosen = []; renderSelection(); };
(async () => {
  busy = true; renderSelection();
  try {
    const response = await fetch("/api/state");
    if (response.ok) { game = await response.json(); renderGame(); }
    else if (response.status !== 404) throw new Error("Ошибка сервера");
  } catch (_) {
    $("message").textContent = "Нет связи с дилером. Попробуйте обновить страницу.";
  } finally { busy = false; renderSelection(); }
})();
