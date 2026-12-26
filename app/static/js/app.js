"use strict";
const $ = (selector, root = document) => root.querySelector(selector);
const csrf = $('meta[name="csrf-token"]').content;
const make = (tag, props = {}) => Object.assign(document.createElement(tag), props);

function notify(message, kind = "error") {
  const box = make("div", { className: `notice ${kind}`, textContent: message });
  $("#toast").replaceChildren(box);
  box.scrollIntoView({ block: "nearest" });
}

/* Menu no celular */
const toggle = $("#menu-toggle");
toggle.addEventListener("click", () => {
  const open = document.body.classList.toggle("menu-open");
  toggle.setAttribute("aria-expanded", open);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.body.classList.contains("menu-open")) { toggle.click(); toggle.focus(); }
});
$("#content").addEventListener("click", () => { if (document.body.classList.contains("menu-open")) toggle.click(); });

/* Janelas: detalhes, vídeo e confirmação */
const detail = $("#detail");
const confirmBox = $("#confirm");
let pending = null;
document.addEventListener("click", (event) => {
  const link = event.target.closest("a[data-detail]");
  if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey && event.button === 0) {
    event.preventDefault();
    $("#detail-body").replaceChildren(make("p", { className: "muted", textContent: "Carregando" }));
    detail.showModal();
    htmx.ajax("GET", link.getAttribute("href"), "#detail-body");
    return;
  }
  const poster = event.target.closest("[data-video]");
  if (poster) {
    const video = make("video", { src: poster.dataset.video, controls: true, autoplay: true, playsInline: true, className: "player" });
    $("#detail-body").replaceChildren(make("h2", { textContent: poster.dataset.name }), video);
    detail.showModal();
    return;
  }
  const close = event.target.closest("[data-close]");
  if (close) close.closest("dialog").close();
  else if (event.target.nodeName === "DIALOG") event.target.close();
});
detail.addEventListener("close", () => $("#detail-body").replaceChildren());
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.dataset.confirm && form !== pending) {
    event.preventDefault();
    pending = form;
    $("#confirm-text").textContent = form.dataset.confirm;
    $("#confirm-ok").textContent = form.dataset.confirmLabel;
    confirmBox.returnValue = "";
    confirmBox.showModal();
    return;
  }
  if (form.method === "post") {
    // Depois do envio, para não remover o botão dos dados do formulário.
    setTimeout(() => form.querySelectorAll("button").forEach((b) => { b.disabled = true; b.classList.add("busy"); }));
  }
});
$("#confirm-ok").addEventListener("click", () => { const form = pending; confirmBox.close("ok"); form.requestSubmit(); });
confirmBox.addEventListener("close", () => { if (confirmBox.returnValue !== "ok") pending = null; });
window.addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });

/* Erros do HTMX */
document.addEventListener("htmx:responseError", () => notify("Não foi possível carregar. Recarregue a página."));
document.addEventListener("htmx:sendError", () => notify("Sem conexão com o servidor."));

/* Contador da legenda */
document.querySelectorAll("[data-count]").forEach((field) => field.addEventListener("input", () => {
  document.getElementById(field.dataset.count).textContent = field.value.length;
}));

/* Fila: atualização automática e reordenação */
const queue = $("#queue");
if (queue) {
  let dragged = null;
  let saving = false;
  const ids = () => [...queue.querySelectorAll("[data-id]")].map((row) => row.dataset.id);
  const refresh = () => htmx.trigger(queue, "refresh");
  setInterval(() => {
    if (!dragged && !saving && !document.hidden && !$("dialog[open]") && !queue.contains(document.activeElement)) refresh();
  }, 20000);

  async function save(focusId, direction) {
    saving = true;
    try {
      const response = await fetch("/queue/reorder", {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: JSON.stringify({ ids: ids() }),
      });
      if (response.status === 401) { location.href = "/login"; return; }
      if (response.ok) notify("Ordem salva.", "success");
      else notify((await response.json()).detail);
    } catch { notify("Sem conexão com o servidor. A ordem não foi salva."); }
    finally { saving = false; }
    if (focusId) queue.addEventListener("htmx:afterSettle", () => $(`[data-id="${focusId}"] [data-move="${direction}"]`, queue)?.focus(), { once: true });
    refresh();
  }
  const sibling = (row, direction) => {
    const rows = [...queue.querySelectorAll("[data-id]")];
    return rows[rows.indexOf(row) + direction];
  };
  queue.addEventListener("click", (event) => {
    const button = event.target.closest("[data-move]");
    if (!button || saving) return;
    const row = button.closest("[data-id]");
    const other = sibling(row, Number(button.dataset.move));
    if (!other) return;
    button.dataset.move === "1" ? other.after(row) : other.before(row);
    save(row.dataset.id, button.dataset.move);
  });
  let before = "";
  queue.addEventListener("dragstart", (event) => {
    const row = event.target.closest?.("[data-id]");
    if (!row || saving) { event.preventDefault(); return; }
    dragged = row; before = ids().join();
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", row.dataset.id);
    row.classList.add("dragging");
  });
  queue.addEventListener("dragover", (event) => {
    const over = event.target.closest("[data-id]");
    if (!dragged) return;
    event.preventDefault();
    if (!over || over === dragged) return;
    const box = over.getBoundingClientRect();
    event.clientY > box.top + box.height / 2 ? over.after(dragged) : over.before(dragged);
  });
  queue.addEventListener("drop", (event) => event.preventDefault());
  queue.addEventListener("dragend", () => {
    if (!dragged) return;
    dragged.classList.remove("dragging"); dragged = null;
    if (ids().join() !== before) save();
  });
}

/* Upload */
const upload = $("#upload");
if (upload) {
  const input = $("#file"), drop = $("#drop"), preview = $("#preview"), send = $("#send"), reset = $("#reset"), message = $("#upload-message");
  const maxMb = Number(upload.dataset.maxMb);
  let file = null, request = null, url = null;
  const size = (bytes) => `${(bytes / 1048576).toFixed(1).replace(".", ",")} MB`;
  const clock = (s) => `${Math.floor(Math.round(s) / 60)}:${String(Math.round(s) % 60).padStart(2, "0")}`;
  const say = (text, kind = "error") => message.replaceChildren(...(text ? [make("div", { className: `notice ${kind}`, textContent: text })] : []));

  function choose(selected) {
    if (!selected) return;
    clear();
    const problem = !/\.(mp4|mov)$/i.test(selected.name) ? "Envie um arquivo .mp4 ou .mov."
      : selected.size > maxMb * 1048576 ? `O arquivo tem ${size(selected.size)} e passa do limite de ${maxMb} MB.` : "";
    if (problem) { notify(problem); return; }
    $("#toast").replaceChildren();
    file = selected; url = URL.createObjectURL(file); preview.src = url;
    $("#f-name").textContent = file.name; $("#f-size").textContent = size(file.size);
    drop.hidden = true; $("#chosen").hidden = false; send.focus();
  }
  function clear() {
    if (url) URL.revokeObjectURL(url);
    preview.removeAttribute("src"); preview.load(); input.value = ""; file = url = null; say("");
    $("#f-duration").textContent = $("#f-resolution").textContent = "Lendo"; $("#f-date").textContent = "Ainda não enviado";
    $("#progress").hidden = true; $("#chosen").hidden = true; drop.hidden = false; send.hidden = false; send.disabled = false; reset.textContent = "Escolher outro";
  }
  preview.addEventListener("loadedmetadata", () => {
    $("#f-duration").textContent = clock(preview.duration);
    $("#f-resolution").textContent = preview.videoWidth ? `${preview.videoWidth} × ${preview.videoHeight}` : "O servidor vai verificar";
  });
  preview.addEventListener("error", () => {
    if (file) $("#f-duration").textContent = $("#f-resolution").textContent = "O servidor vai verificar";
  });
  input.addEventListener("change", () => choose(input.files[0]));
  ["dragenter", "dragover"].forEach((name) => drop.addEventListener(name, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((name) => drop.addEventListener(name, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (event) => choose(event.dataTransfer.files[0]));
  reset.addEventListener("click", () => { request ? request.abort() : clear(); });
  window.addEventListener("beforeunload", (event) => { if (request) event.preventDefault(); });

  send.addEventListener("click", () => {
    say(""); send.disabled = true; reset.textContent = "Interromper envio"; $("#progress").hidden = false;
    const bar = $("#progress progress"), text = $("#progress-text");
    bar.value = 0; text.textContent = "Enviando";
    request = new XMLHttpRequest();
    request.open("POST", "/api/videos");
    request.setRequestHeader("X-CSRF-Token", csrf);
    request.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    request.setRequestHeader("Content-Type", file.type || "application/octet-stream");
    request.upload.onprogress = (event) => {
      const percent = Math.floor((event.loaded / event.total) * 100);
      bar.value = percent; text.textContent = percent < 100 ? `Enviando: ${percent}%` : "Verificando o vídeo";
    };
    request.upload.onload = () => { bar.removeAttribute("value"); text.textContent = "Verificando o vídeo"; };
    const end = (error) => { request = null; reset.textContent = "Escolher outro"; if (error) { $("#progress").hidden = true; send.disabled = false; say(error); } };
    request.onerror = () => end("O envio foi interrompido. Confira a conexão e tente de novo.");
    request.onabort = () => end("Envio interrompido.");
    request.onload = () => {
      let body = {};
      try { body = JSON.parse(request.responseText); } catch { /* resposta do proxy, sem JSON */ }
      const status = request.status;
      if (status === 201) {
        end(); $("#progress").hidden = true; send.hidden = true; reset.textContent = "Enviar outro vídeo";
        $("#f-date").textContent = new Date(body.created_at).toLocaleString("pt-BR");
        $("#f-duration").textContent = clock(body.duration); $("#f-resolution").textContent = `${body.width} × ${body.height}`;
        const done = make("div", { className: "notice success" });
        done.append("Vídeo na biblioteca. ", make("a", { href: `/schedule/new?video_id=${body.id}`, textContent: "Agendar este Reel" }));
        message.replaceChildren(done);
      } else end(body.detail || (status === 413 ? "O arquivo passa do limite do servidor." : `O servidor respondeu com erro ${status}.`));
    };
    request.send(file);
  });
}
