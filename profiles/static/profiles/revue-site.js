/* Retours bêta & Revue en temps réel sur neovillage.org & almanak.neovillage.org.
   - Strictement invisible pour les visiteurs non connectés.
   - Phase bêta ouverte à tout membre connecté (chacun voit ses propres retours ;
     les éditeurs et superadmins voient tous les retours + la Boîte de réception /revue-site/).
   - Micro vocal souverain MediaRecorder (négociation MIME Artek : iOS, Android, Firefox, Chrome),
     capture d'écran (bouton photo + coller Ctrl+V), pointeur d'élément et punaises numérotées. */
(function () {
  "use strict";
  if (window.self !== window.top) return;
  if (window.__NV_REVUE_INIT__) return;
  window.__NV_REVUE_INIT__ = true;

  var API_BASE = typeof window.ALMA_API_BASE === "string"
    ? window.ALMA_API_BASE
    : (location.hostname === "almanak.neovillage.org" ? "" : "https://almanak.neovillage.org");
  var ENDPOINT = API_BASE + "/api/revue-site/commentaires/";
  var HEADERS_JSON = {
    "Content-Type": "application/json",
    "X-Requested-With": "AlmanakRevue",
  };
  var HEADERS_FORM = {
    "X-Requested-With": "AlmanakRevue",
  };

  var state = {
    monte: false,
    estEditeur: false,
    lienBoite: "",
    ouvert: false,
    modePointeur: false,
    portee: "page",     // "page" | "site"
    statut: "ouvert",   // "ouvert" | "resolu"
    commentaires: [],
    nbTotalOuverts: 0,
    cible: null,
    // Vocal MediaRecorder (Artek pattern)
    recActif: false,
    recorder: null,
    stream: null,
    chunks: [],
    recDebut: 0,
    recTimer: null,
    audioBlob: null,
    audioMime: "",
    audioDureeS: 0,
    audioPreviewUrl: "",
    // Capture image
    captureFile: null,
    capturePreviewUrl: "",
    messageInfo: "",
  };

  var ui = {};
  var survolEl = null;

  function peutMonter(ses) {
    if (!ses || !ses.connecte) return false;
    if (ses.est_superadmin || ses.est_editeur) return true;
    return ses.revue_beta_ouverte !== false;
  }

  function negocierAudioMime() {
    if (typeof window.MediaRecorder === "undefined") return "";
    var cands = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
    for (var i = 0; i < cands.length; i++) {
      if (typeof MediaRecorder.isTypeSupported === "function" && MediaRecorder.isTypeSupported(cands[i])) {
        return cands[i];
      }
    }
    return "";
  }

  function formaterChrono(ms) {
    var sec = Math.max(0, Math.floor(ms / 1000));
    var m = String(Math.floor(sec / 60)).padStart(2, "0");
    var s = String(sec % 60).padStart(2, "0");
    return m + ":" + s;
  }

  function injectStyle() {
    if (document.getElementById("nv-revue-style")) return;
    var s = document.createElement("style");
    s.id = "nv-revue-style";
    s.textContent =
      ".nvr-fab{position:fixed;left:18px;bottom:18px;z-index:9998;display:inline-flex;align-items:center;gap:7px;padding:9px 14px;border-radius:999px;border:1px solid #cdbfa6;background:#1f1b16;color:#faf6ee;font:600 13px/1 system-ui,-apple-system,sans-serif;cursor:pointer;box-shadow:0 6px 20px rgba(31,27,22,.28);transition:transform .15s}" +
      ".nvr-fab:hover{transform:translateY(-1px);background:#2e261f}" +
      ".nvr-fab.actif{background:#b0643f;border-color:#b0643f}" +
      ".nvr-badge{display:inline-flex;align-items:center;justify-content:center;min-width:19px;height:19px;padding:0 5px;border-radius:999px;background:#b0643f;color:#fff;font-size:11px;font-weight:700}" +
      ".nvr-fab.actif .nvr-badge{background:#1f1b16}" +
      ".nvr-panel{position:fixed;left:18px;bottom:64px;z-index:9998;width:372px;max-width:calc(100vw - 24px);max-height:78vh;display:flex;flex-direction:column;background:#faf6ee;color:#1f1b16;border:1px solid #cdbfa6;border-radius:14px;box-shadow:0 18px 46px rgba(31,27,22,.26);font-family:system-ui,-apple-system,sans-serif;overflow:hidden}" +
      ".nvr-panel[hidden]{display:none}" +
      ".nvr-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 13px;background:#1f1b16;color:#faf6ee;font-size:13px;font-weight:600}" +
      ".nvr-head-actions{display:flex;align-items:center;gap:8px}" +
      ".nvr-head a{color:#f2d7b6;text-decoration:none;font-size:11.5px;border:1px solid rgba(250,246,238,.28);padding:3px 8px;border-radius:999px}" +
      ".nvr-head a:hover{background:rgba(250,246,238,.12)}" +
      ".nvr-head button{background:none;border:0;color:#faf6ee;font-size:18px;cursor:pointer;padding:2px 5px;line-height:1}" +
      ".nvr-bar{display:flex;gap:6px;flex-wrap:wrap;padding:9px 11px;border-bottom:1px solid #e2d7c5;background:#f4ede1}" +
      ".nvr-btn{border:1px solid #cdbfa6;background:#fff;color:#1f1b16;border-radius:999px;padding:6px 11px;font-size:12px;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:4px}" +
      ".nvr-btn:hover{border-color:#b0643f;color:#8a4a2b}" +
      ".nvr-btn.pri{background:#b0643f;border-color:#b0643f;color:#fff}" +
      ".nvr-btn.pri:hover{background:#8a4a2b;color:#fff}" +
      ".nvr-btn.rec{background:#9b2c2c;border-color:#9b2c2c;color:#fff}" +
      ".nvr-btn.on{background:#1f1b16;border-color:#1f1b16;color:#faf6ee}" +
      ".nvr-tabs{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:7px 11px;border-bottom:1px solid #e2d7c5;font-size:12px}" +
      ".nvr-tabs button{border:0;background:none;padding:3px 7px;border-radius:6px;cursor:pointer;color:#6b4f3a;font-size:12px;font-weight:600}" +
      ".nvr-tabs button.on{background:#e8decb;color:#1f1b16}" +
      ".nvr-form{padding:10px 12px;border-bottom:1px solid #e2d7c5;background:#fffdf8;display:flex;flex-direction:column;gap:7px;overflow-y:auto;max-height:46vh}" +
      ".nvr-form[hidden]{display:none}" +
      ".nvr-cible{font-size:11px;color:#6b4f3a;background:#f4ede1;border:1px solid #e2d7c5;border-radius:8px;padding:6px 8px;word-break:break-word}" +
      ".nvr-row{display:flex;gap:6px;align-items:center;flex-wrap:wrap}" +
      ".nvr-form select,.nvr-form textarea{width:100%;box-sizing:border-box;border:1px solid #cdbfa6;border-radius:8px;padding:7px 9px;font:13px/1.35 system-ui,-apple-system,sans-serif;background:#fff;color:#1f1b16}" +
      ".nvr-form textarea{resize:vertical;min-height:58px}" +
      ".nvr-media-prev{display:flex;align-items:center;gap:8px;background:#f4ede1;border:1px solid #e2d7c5;border-radius:8px;padding:6px 8px;font-size:11.5px}" +
      ".nvr-media-prev[hidden]{display:none}" +
      ".nvr-media-prev audio{flex:1;height:32px;min-width:0}" +
      ".nvr-media-prev img{max-height:64px;max-width:110px;border-radius:6px;border:1px solid #cdbfa6}" +
      ".nvr-loi25{font-size:10.5px;color:#7d6652;line-height:1.3;margin:0}" +
      ".nvr-list{flex:1;overflow-y:auto;padding:10px 11px;display:flex;flex-direction:column;gap:8px}" +
      ".nvr-item{background:#fff;border:1px solid #e2d7c5;border-radius:10px;padding:9px 10px;font-size:12.5px;line-height:1.4}" +
      ".nvr-item.resolu{opacity:.65}" +
      ".nvr-meta{display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:11px;color:#6b4f3a;margin-bottom:4px;flex-wrap:wrap}" +
      ".nvr-cat{display:inline-block;padding:1px 7px;border-radius:999px;background:#f4ede1;color:#8a4a2b;font-weight:700;font-size:10.5px}" +
      ".nvr-path{font-family:monospace;font-size:10.5px;color:#6b4f3a;background:#f7f2e8;padding:2px 5px;border-radius:4px;margin-bottom:5px;display:inline-block;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
      ".nvr-extrait{font-style:italic;color:#6b4f3a;font-size:11.5px;margin:2px 0 5px;border-left:2px solid #cdbfa6;padding-left:6px}" +
      ".nvr-item audio{width:100%;height:32px;margin-top:6px}" +
      ".nvr-trans{margin-top:5px;font-size:11.5px;color:#2e4a33;background:#eef5ef;border-left:2px solid #2e4a33;padding:4px 7px;border-radius:0 6px 6px 0}" +
      ".nvr-thumb{margin-top:6px;max-width:100%;max-height:120px;border-radius:6px;border:1px solid #cdbfa6;display:block}" +
      ".nvr-actions{display:flex;gap:6px;margin-top:6px;flex-wrap:wrap}" +
      ".nvr-actions button{border:1px solid #e2d7c5;background:#faf6ee;color:#1f1b16;border-radius:6px;padding:3px 8px;font-size:11px;cursor:pointer}" +
      ".nvr-actions button:hover{border-color:#b0643f}" +
      ".nvr-info{padding:6px 12px;font-size:11.5px;color:#2e4a33;background:#eef5ef;border-top:1px solid #cfe0d2}" +
      ".nvr-info:empty{display:none}" +
      ".nvr-hover{outline:2px dashed #b0643f !important;outline-offset:2px !important;cursor:crosshair !important}" +
      ".nvr-banner{position:fixed;top:12px;left:50%;transform:translateX(-50%);z-index:9999;background:#1f1b16;color:#faf6ee;padding:8px 15px;border-radius:999px;font:600 12.5px/1.2 system-ui,-apple-system,sans-serif;box-shadow:0 8px 24px rgba(0,0,0,.28)}" +
      ".nvr-banner[hidden]{display:none}" +
      ".nvr-pin{position:absolute;z-index:9990;min-width:22px;height:22px;padding:0 5px;border-radius:999px;background:#b0643f;color:#fff;border:2px solid #faf6ee;font:700 11px/18px system-ui,sans-serif;text-align:center;box-shadow:0 3px 10px rgba(31,27,22,.32);cursor:pointer;transform:translate(-50%,-50%)}" +
      "@media(max-width:520px){.nvr-panel{left:8px;right:8px;width:auto;bottom:60px;max-height:80vh}.nvr-fab{left:12px;bottom:14px}}";
    document.head.appendChild(s);
  }

  function estWidgetRevue(el) {
    return !!(el && el.closest && el.closest("[data-nv-revue]"));
  }

  function construireSelecteur(el) {
    if (!el || el === document.body || el === document.documentElement) return "body";
    if (el.id && /^[A-Za-z][\w-]*$/.test(el.id)) return "#" + el.id;
    var parts = [];
    var cur = el;
    var depth = 0;
    while (cur && cur.nodeType === 1 && cur !== document.body && depth < 4) {
      var tag = cur.tagName.toLowerCase();
      if (cur.id && /^[A-Za-z][\w-]*$/.test(cur.id)) {
        parts.unshift(tag + "#" + cur.id);
        break;
      }
      var cls = Array.prototype.slice.call(cur.classList || [])
        .filter(function (c) { return c && c.indexOf("nvr-") !== 0; })
        .slice(0, 2);
      if (cls.length) tag += "." + cls.join(".");
      parts.unshift(tag);
      cur = cur.parentElement;
      depth++;
    }
    return parts.join(" > ").slice(0, 280);
  }

  function extraireTexte(el) {
    if (!el) return "";
    var txt = (el.innerText || el.getAttribute("aria-label") || el.getAttribute("alt") || "").replace(/\s+/g, " ").trim();
    return txt.slice(0, 160);
  }

  function viewportLabel() {
    var w = window.innerWidth || 0;
    var h = window.innerHeight || 0;
    return (w < 720 ? "mobile" : "desktop") + " " + w + "x" + h;
  }

  function setInfo(msg) {
    state.messageInfo = msg || "";
    if (ui.info) ui.info.textContent = state.messageInfo;
    if (msg) {
      setTimeout(function () {
        if (state.messageInfo === msg) {
          state.messageInfo = "";
          if (ui.info) ui.info.textContent = "";
        }
      }, 4000);
    }
  }

  function effacerAudio() {
    if (state.audioPreviewUrl) {
      URL.revokeObjectURL(state.audioPreviewUrl);
      state.audioPreviewUrl = "";
    }
    state.audioBlob = null;
    state.audioMime = "";
    state.audioDureeS = 0;
    if (ui.audioPrev) ui.audioPrev.hidden = true;
    if (ui.audioPlayer) ui.audioPlayer.src = "";
  }

  function effacerCapture() {
    if (state.capturePreviewUrl) {
      URL.revokeObjectURL(state.capturePreviewUrl);
      state.capturePreviewUrl = "";
    }
    state.captureFile = null;
    if (ui.capturePrev) ui.capturePrev.hidden = true;
    if (ui.captureImg) ui.captureImg.src = "";
    if (ui.captureInput) ui.captureInput.value = "";
  }

  function arreterFluxMicro() {
    if (state.recTimer) { clearInterval(state.recTimer); state.recTimer = null; }
    if (state.stream) {
      state.stream.getTracks().forEach(function (t) { try { t.stop(); } catch (_) {} });
      state.stream = null;
    }
    state.recActif = false;
    state.recorder = null;
    if (ui.btnRec) {
      ui.btnRec.classList.remove("rec");
      ui.btnRec.textContent = "🎙 Enregistrer un vocal";
    }
  }

  function basculerVocal() {
    if (state.recActif && state.recorder) {
      try { state.recorder.stop(); } catch (_) { arreterFluxMicro(); }
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof window.MediaRecorder === "undefined") {
      setInfo("Enregistrement vocal indisponible sur ce navigateur.");
      return;
    }
    effacerAudio();
    navigator.mediaDevices.getUserMedia({ audio: true })
      .then(function (stream) {
        state.stream = stream;
        state.chunks = [];
        var mime = negocierAudioMime();
        var rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
        state.recorder = rec;
        state.audioMime = mime || rec.mimeType || "audio/webm";
        state.recDebut = Date.now();
        state.recActif = true;

        ui.btnRec.classList.add("rec");
        ui.btnRec.textContent = "⏹ Arrêter 00:00";
        state.recTimer = setInterval(function () {
          if (ui.btnRec) ui.btnRec.textContent = "⏹ Arrêter " + formaterChrono(Date.now() - state.recDebut);
        }, 500);

        rec.ondataavailable = function (ev) {
          if (ev.data && ev.data.size > 0) state.chunks.push(ev.data);
        };
        rec.onstop = function () {
          var dureeS = Math.max(1, Math.round((Date.now() - state.recDebut) / 1000));
          var mimeFinal = state.audioMime || "audio/webm";
          var blob = new Blob(state.chunks, { type: mimeFinal });
          arreterFluxMicro();
          if (!blob.size) {
            setInfo("Enregistrement vide.");
            return;
          }
          state.audioBlob = blob;
          state.audioDureeS = dureeS;
          state.audioPreviewUrl = URL.createObjectURL(blob);
          ui.audioPlayer.src = state.audioPreviewUrl;
          ui.audioMeta.textContent = "🎙 " + formaterChrono(dureeS * 1000);
          ui.audioPrev.hidden = false;
          setInfo("Vocal prêt — tu peux l'écouter ou cliquer Envoyer.");
        };
        rec.start(250);
      })
      .catch(function () {
        arreterFluxMicro();
        setInfo("Accès micro refusé ou indisponible.");
      });
  }

  function attacherCapture(file) {
    if (!file || !file.type || file.type.indexOf("image/") !== 0) {
      setInfo("Choisis une image (PNG, JPG ou WebP).");
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      setInfo("Image trop lourde (max 8 Mo).");
      return;
    }
    effacerCapture();
    state.captureFile = file;
    state.capturePreviewUrl = URL.createObjectURL(file);
    ui.captureImg.src = state.capturePreviewUrl;
    ui.capturePrev.hidden = false;
    setInfo("Capture jointe.");
  }

  function effacerPunaises() {
    document.querySelectorAll(".nvr-pin").forEach(function (p) { p.remove(); });
  }

  function dessinerPunaises() {
    effacerPunaises();
    if (!state.ouvert) return;
    var cheminCourant = location.pathname || "/";
    state.commentaires.forEach(function (c) {
      if (c.statut !== "ouvert" || !c.selecteur || c.chemin !== cheminCourant) return;
      var cible = null;
      try { cible = document.querySelector(c.selecteur); } catch (_) { cible = null; }
      if (!cible) return;
      var rect = cible.getBoundingClientRect();
      if (!rect.width && !rect.height) return;
      var pin = document.createElement("button");
      pin.type = "button";
      pin.className = "nvr-pin";
      pin.setAttribute("data-nv-revue", "1");
      pin.textContent = "#" + c.id;
      pin.title = "[" + c.categorie_label + "] " + (c.texte || c.transcription || "Vocal");
      pin.style.left = Math.max(14, Math.min(window.innerWidth - 14, rect.left + window.scrollX + 12)) + "px";
      pin.style.top = Math.max(14, rect.top + window.scrollY + 12) + "px";
      pin.addEventListener("click", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        var item = ui.list && ui.list.querySelector('[data-cid="' + c.id + '"]');
        if (item) {
          item.scrollIntoView({ behavior: "smooth", block: "center" });
          item.style.borderColor = "#b0643f";
          setTimeout(function () { item.style.borderColor = ""; }, 1800);
        }
      });
      document.body.appendChild(pin);
    });
  }

  function majBadge() {
    if (!ui.badge) return;
    var n = state.portee === "page" && state.statut === "ouvert"
      ? state.commentaires.length
      : state.nbTotalOuverts;
    ui.badge.textContent = String(n);
    ui.badge.hidden = n === 0;
  }

  function chargerCommentaires() {
    var params = ["statut=" + encodeURIComponent(state.statut)];
    if (state.portee === "page") {
      params.push("domaine=" + encodeURIComponent(location.hostname));
      params.push("chemin=" + encodeURIComponent(location.pathname || "/"));
    }
    fetch(ENDPOINT + "?" + params.join("&"), { credentials: "include" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.ok) return;
        state.commentaires = d.commentaires || [];
        state.nbTotalOuverts = d.nb_ouverts_total || 0;
        majBadge();
        rendreListe();
        dessinerPunaises();
      })
      .catch(function () {});
  }

  function activerPointeur(on) {
    state.modePointeur = !!on;
    if (!on && survolEl) {
      survolEl.classList.remove("nvr-hover");
      survolEl = null;
    }
    if (ui.btnPoint) ui.btnPoint.classList.toggle("on", state.modePointeur);
    if (ui.banner) ui.banner.hidden = !state.modePointeur;
  }

  function ouvrirFormulaire(cible) {
    state.cible = cible || { selecteur: "", extrait: "" };
    ui.form.hidden = false;
    ui.cibleBox.textContent = state.cible.selecteur
      ? ("Cible : " + state.cible.selecteur + (state.cible.extrait ? " — « " + state.cible.extrait + " »" : ""))
      : ("Page : " + location.hostname + (location.pathname || "/") + " (" + viewportLabel() + ")");
    ui.textarea.focus();
  }

  function rendreListe() {
    if (!ui.list) return;
    ui.list.innerHTML = "";
    if (!state.commentaires.length) {
      var vide = document.createElement("p");
      vide.style.cssText = "margin:8px 2px;color:#6b4f3a;font-size:12.5px;text-align:center";
      vide.textContent = state.statut === "ouvert"
        ? "Aucun retour ici. Pointe un élément ou enregistre un vocal rapide !"
        : "Aucun retour résolu.";
      ui.list.appendChild(vide);
      return;
    }
    state.commentaires.forEach(function (c) {
      var card = document.createElement("div");
      card.className = "nvr-item" + (c.statut === "resolu" ? " resolu" : "");
      card.setAttribute("data-cid", String(c.id));

      var meta = document.createElement("div");
      meta.className = "nvr-meta";
      var cat = document.createElement("span");
      cat.className = "nvr-cat";
      cat.textContent = "#" + c.id + " · " + c.categorie_label;
      var info = document.createElement("span");
      info.textContent = c.auteur + " · " + c.cree_le;
      meta.appendChild(cat);
      meta.appendChild(info);
      card.appendChild(meta);

      var path = document.createElement("div");
      path.className = "nvr-path";
      path.textContent = c.domaine + c.chemin + (c.selecteur ? " · " + c.selecteur : "");
      card.appendChild(path);

      if (c.extrait) {
        var ex = document.createElement("div");
        ex.className = "nvr-extrait";
        ex.textContent = "« " + c.extrait + " »";
        card.appendChild(ex);
      }

      if (c.texte) {
        var body = document.createElement("div");
        body.textContent = c.texte;
        card.appendChild(body);
      }

      if (c.audio_url) {
        var aud = document.createElement("audio");
        aud.controls = true;
        aud.preload = "none";
        aud.crossOrigin = "use-credentials";
        aud.src = c.audio_url;
        card.appendChild(aud);
        if (c.transcription) {
          var tr = document.createElement("div");
          tr.className = "nvr-trans";
          tr.textContent = c.transcription;
          card.appendChild(tr);
        }
      }

      if (c.capture_url) {
        var linkImg = document.createElement("a");
        linkImg.href = c.capture_url;
        linkImg.target = "_blank";
        linkImg.rel = "noopener";
        var img = document.createElement("img");
        img.className = "nvr-thumb";
        img.src = c.capture_url;
        img.alt = "Capture #" + c.id;
        img.loading = "lazy";
        linkImg.appendChild(img);
        card.appendChild(linkImg);
      }

      var actions = document.createElement("div");
      actions.className = "nvr-actions";
      if (state.estEditeur) {
        var btnToggle = document.createElement("button");
        btnToggle.type = "button";
        btnToggle.textContent = c.statut === "resolu" ? "↺ Rouvrir" : "✓ Résolu";
        btnToggle.addEventListener("click", function () {
          var next = c.statut === "resolu" ? "ouvert" : "resolu";
          fetch(ENDPOINT + c.id + "/", {
            method: "PATCH",
            credentials: "include",
            headers: HEADERS_JSON,
            body: JSON.stringify({ statut: next }),
          }).then(function (r) {
            if (r.ok) {
              setInfo(next === "resolu" ? "Retour #" + c.id + " résolu." : "Retour #" + c.id + " rouvert.");
              chargerCommentaires();
            }
          });
        });
        actions.appendChild(btnToggle);
      }

      if (c.selecteur && c.chemin === (location.pathname || "/")) {
        var btnVoir = document.createElement("button");
        btnVoir.type = "button";
        btnVoir.textContent = "👁 Voir";
        btnVoir.addEventListener("click", function () {
          try {
            var target = document.querySelector(c.selecteur);
            if (target) {
              target.scrollIntoView({ behavior: "smooth", block: "center" });
              target.classList.add("nvr-hover");
              setTimeout(function () { target.classList.remove("nvr-hover"); }, 1800);
            }
          } catch (_) {}
        });
        actions.appendChild(btnVoir);
      }

      var btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.textContent = "🗑";
      btnDel.title = "Supprimer";
      btnDel.addEventListener("click", function () {
        fetch(ENDPOINT + c.id + "/", {
          method: "DELETE",
          credentials: "include",
          headers: HEADERS_JSON,
        }).then(function (r) {
          if (r.ok) {
            setInfo("Retour #" + c.id + " supprimé.");
            chargerCommentaires();
          }
        });
      });
      actions.appendChild(btnDel);

      card.appendChild(actions);
      ui.list.appendChild(card);
    });
  }

  function copierMarkdown() {
    var url = ENDPOINT + "?statut=ouvert&format=md" +
      (state.portee === "page" ? "&domaine=" + encodeURIComponent(location.hostname) + "&chemin=" + encodeURIComponent(location.pathname || "/") : "");
    fetch(url, { credentials: "include" })
      .then(function (r) { return r.ok ? r.text() : ""; })
      .then(function (md) {
        if (!md) return;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          return navigator.clipboard.writeText(md).then(function () {
            setInfo("Copié en #siteneovillage !");
          });
        }
        setInfo("Export prêt sur /revue-site/");
      });
  }

  function monter(ses) {
    if (state.monte) return;
    state.monte = true;
    state.estEditeur = !!(ses && (ses.est_superadmin || ses.est_editeur));
    state.lienBoite = (ses && ses.liens && ses.liens.revue_site) || (API_BASE + "/revue-site/");
    injectStyle();

    var banner = document.createElement("div");
    banner.className = "nvr-banner";
    banner.setAttribute("data-nv-revue", "1");
    banner.hidden = true;
    banner.textContent = "Mode pointeur : clique n’importe quel élément à commenter (Échap pour annuler)";
    document.body.appendChild(banner);
    ui.banner = banner;

    var fab = document.createElement("button");
    fab.type = "button";
    fab.className = "nvr-fab";
    fab.setAttribute("data-nv-revue", "1");
    fab.setAttribute("aria-label", state.estEditeur ? "Mode revue et retours bêta" : "Donner un retour bêta");
    var fabTxt = document.createElement("span");
    fabTxt.textContent = state.estEditeur ? "✎ Revue" : "💬 Retour bêta";
    var badge = document.createElement("span");
    badge.className = "nvr-badge";
    badge.hidden = true;
    fab.appendChild(fabTxt);
    fab.appendChild(badge);
    document.body.appendChild(fab);
    ui.fab = fab;
    ui.badge = badge;

    var panel = document.createElement("aside");
    panel.className = "nvr-panel";
    panel.setAttribute("data-nv-revue", "1");
    panel.hidden = true;

    var head = document.createElement("div");
    head.className = "nvr-head";
    var headTitle = document.createElement("span");
    headTitle.textContent = (state.estEditeur ? "✎ Revue · " : "💬 Retour bêta · ") + location.hostname;
    var headActions = document.createElement("div");
    headActions.className = "nvr-head-actions";
    if (state.estEditeur) {
      var inboxLink = document.createElement("a");
      inboxLink.href = state.lienBoite;
      inboxLink.textContent = "📥 Boîte";
      inboxLink.title = "Ouvrir la boîte de réception Bêta dans Almanak";
      headActions.appendChild(inboxLink);
    }
    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", function () { basculer(false); });
    headActions.appendChild(closeBtn);
    head.appendChild(headTitle);
    head.appendChild(headActions);
    panel.appendChild(head);

    var bar = document.createElement("div");
    bar.className = "nvr-bar";
    var btnPoint = document.createElement("button");
    btnPoint.type = "button";
    btnPoint.className = "nvr-btn pri";
    btnPoint.textContent = "🎯 Pointer";
    btnPoint.addEventListener("click", function () { activerPointeur(!state.modePointeur); });
    ui.btnPoint = btnPoint;

    var btnPage = document.createElement("button");
    btnPage.type = "button";
    btnPage.className = "nvr-btn";
    btnPage.textContent = "+ Retour page";
    btnPage.addEventListener("click", function () {
      activerPointeur(false);
      ouvrirFormulaire(null);
    });

    bar.appendChild(btnPoint);
    bar.appendChild(btnPage);
    if (state.estEditeur) {
      var btnCopy = document.createElement("button");
      btnCopy.type = "button";
      btnCopy.className = "nvr-btn";
      btnCopy.textContent = "📋 MD";
      btnCopy.title = "Copier les retours ouverts en #siteneovillage";
      btnCopy.addEventListener("click", copierMarkdown);
      bar.appendChild(btnCopy);
    }
    panel.appendChild(bar);

    var form = document.createElement("form");
    form.className = "nvr-form";
    form.hidden = true;
    var cibleBox = document.createElement("div");
    cibleBox.className = "nvr-cible";
    var selCat = document.createElement("select");
    [["idee", "Idée"], ["design", "Design"], ["texte", "Texte"], ["bug", "Bug"], ["retirer", "À retirer"]].forEach(function (pair) {
      var o = document.createElement("option");
      o.value = pair[0];
      o.textContent = pair[1];
      selCat.appendChild(o);
    });
    var ta = document.createElement("textarea");
    ta.placeholder = "Écris ta remarque, enregistre un vocal ou colle une capture (Ctrl+V)…";
    ta.maxLength = 2000;

    // Pré-écoute vocal MediaRecorder
    var audioPrev = document.createElement("div");
    audioPrev.className = "nvr-media-prev";
    audioPrev.hidden = true;
    var audioMeta = document.createElement("span");
    var audioPlayer = document.createElement("audio");
    audioPlayer.controls = true;
    var btnRmAud = document.createElement("button");
    btnRmAud.type = "button";
    btnRmAud.className = "nvr-btn";
    btnRmAud.textContent = "✕";
    btnRmAud.addEventListener("click", effacerAudio);
    audioPrev.appendChild(audioMeta);
    audioPrev.appendChild(audioPlayer);
    audioPrev.appendChild(btnRmAud);
    ui.audioPrev = audioPrev;
    ui.audioMeta = audioMeta;
    ui.audioPlayer = audioPlayer;

    // Aperçu capture image
    var capturePrev = document.createElement("div");
    capturePrev.className = "nvr-media-prev";
    capturePrev.hidden = true;
    var captureImg = document.createElement("img");
    captureImg.alt = "Aperçu capture";
    var btnRmCap = document.createElement("button");
    btnRmCap.type = "button";
    btnRmCap.className = "nvr-btn";
    btnRmCap.textContent = "✕ Retirer";
    btnRmCap.addEventListener("click", effacerCapture);
    capturePrev.appendChild(captureImg);
    capturePrev.appendChild(btnRmCap);
    ui.capturePrev = capturePrev;
    ui.captureImg = captureImg;

    var captureInput = document.createElement("input");
    captureInput.type = "file";
    captureInput.accept = "image/*";
    captureInput.hidden = true;
    captureInput.addEventListener("change", function () {
      if (captureInput.files && captureInput.files[0]) attacherCapture(captureInput.files[0]);
    });
    ui.captureInput = captureInput;

    var row = document.createElement("div");
    row.className = "nvr-row";
    var btnRec = document.createElement("button");
    btnRec.type = "button";
    btnRec.className = "nvr-btn";
    btnRec.style.borderColor = "#a8471f";
    btnRec.style.color = "#a8471f";
    btnRec.style.fontWeight = "700";
    btnRec.textContent = "🎙 Enregistrer un vocal";
    btnRec.addEventListener("click", basculerVocal);
    ui.btnRec = btnRec;

    var btnCap = document.createElement("button");
    btnCap.type = "button";
    btnCap.className = "nvr-btn";
    btnCap.textContent = "📷 Capture";
    btnCap.title = "Joindre une capture (ou Ctrl+V dans le texte)";
    btnCap.addEventListener("click", function () { captureInput.click(); });

    var btnCancel = document.createElement("button");
    btnCancel.type = "button";
    btnCancel.className = "nvr-btn";
    btnCancel.textContent = "Annuler";
    btnCancel.addEventListener("click", function () {
      arreterFluxMicro();
      effacerAudio();
      effacerCapture();
      ta.value = "";
      form.hidden = true;
    });

    var btnSave = document.createElement("button");
    btnSave.type = "submit";
    btnSave.className = "nvr-btn pri";
    btnSave.textContent = "Envoyer";

    row.appendChild(btnRec);
    row.appendChild(btnCap);
    row.appendChild(btnCancel);
    row.appendChild(btnSave);

    var loi25 = document.createElement("p");
    loi25.className = "nvr-loi25";
    loi25.textContent = "Privé (Loi 25) : visible uniquement par toi et l’équipe d’édition pour améliorer le site.";

    form.appendChild(cibleBox);
    form.appendChild(selCat);
    form.appendChild(ta);
    form.appendChild(audioPrev);
    form.appendChild(capturePrev);
    form.appendChild(captureInput);
    form.appendChild(row);
    form.appendChild(loi25);

    // Support du coller Ctrl+V d'une capture d'écran directement dans le formulaire
    form.addEventListener("paste", function (ev) {
      var items = ev.clipboardData && ev.clipboardData.items;
      if (!items) return;
      for (var i = 0; i < items.length; i++) {
        if (items[i].type && items[i].type.indexOf("image/") === 0) {
          var f = items[i].getAsFile();
          if (f) {
            ev.preventDefault();
            attacherCapture(f);
            break;
          }
        }
      }
    });

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      if (state.recActif) {
        setInfo("Clique d'abord ⏹ pour terminer ton vocal.");
        return;
      }
      var txt = ta.value.trim();
      if (txt.length < 2 && !state.audioBlob && !state.captureFile) {
        setInfo("Ajoute un texte, un vocal ou une capture.");
        return;
      }
      btnSave.disabled = true;
      btnSave.textContent = "Envoi…";

      var fd = new FormData();
      fd.append("domaine", location.hostname);
      fd.append("chemin", location.pathname || "/");
      fd.append("selecteur", (state.cible && state.cible.selecteur) || "");
      fd.append("extrait", (state.cible && state.cible.extrait) || "");
      fd.append("viewport", viewportLabel());
      fd.append("categorie", selCat.value);
      fd.append("texte", txt);
      if (state.audioBlob) {
        var ext = state.audioMime.indexOf("mp4") !== -1 ? ".m4a" : (state.audioMime.indexOf("ogg") !== -1 ? ".ogg" : ".webm");
        fd.append("audio", state.audioBlob, "retour" + ext);
        fd.append("audio_duree_s", String(state.audioDureeS || 0));
      }
      if (state.captureFile) {
        fd.append("capture", state.captureFile, state.captureFile.name || "capture.png");
      }

      fetch(ENDPOINT, {
        method: "POST",
        credentials: "include",
        headers: HEADERS_FORM,
        body: fd,
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          if (!res.ok || !res.d.ok) {
            setInfo((res.d && res.d.erreur) || "Impossible d'envoyer.");
            return;
          }
          ta.value = "";
          effacerAudio();
          effacerCapture();
          form.hidden = true;
          state.cible = null;
          setInfo("Retour #" + res.d.commentaire.id + " enregistré — merci !");
          chargerCommentaires();
        })
        .catch(function () { setInfo("Erreur réseau."); })
        .finally(function () {
          btnSave.disabled = false;
          btnSave.textContent = "Envoyer";
        });
    });

    panel.appendChild(form);
    ui.form = form;
    ui.cibleBox = cibleBox;
    ui.textarea = ta;

    var tabs = document.createElement("div");
    tabs.className = "nvr-tabs";
    var grpPortee = document.createElement("div");
    var bPage = document.createElement("button");
    bPage.type = "button";
    bPage.className = "on";
    bPage.textContent = "Cette page";
    var bSite = document.createElement("button");
    bSite.type = "button";
    bSite.textContent = state.estEditeur ? "Tout le site" : "Mes retours";
    bPage.addEventListener("click", function () {
      state.portee = "page"; bPage.className = "on"; bSite.className = ""; chargerCommentaires();
    });
    bSite.addEventListener("click", function () {
      state.portee = "site"; bSite.className = "on"; bPage.className = ""; chargerCommentaires();
    });
    grpPortee.appendChild(bPage);
    grpPortee.appendChild(bSite);

    var grpStatut = document.createElement("div");
    var bOuv = document.createElement("button");
    bOuv.type = "button";
    bOuv.className = "on";
    bOuv.textContent = "Ouverts";
    var bRes = document.createElement("button");
    bRes.type = "button";
    bRes.textContent = "Résolus";
    bOuv.addEventListener("click", function () {
      state.statut = "ouvert"; bOuv.className = "on"; bRes.className = ""; chargerCommentaires();
    });
    bRes.addEventListener("click", function () {
      state.statut = "resolu"; bRes.className = "on"; bOuv.className = ""; chargerCommentaires();
    });
    grpStatut.appendChild(bOuv);
    grpStatut.appendChild(bRes);

    tabs.appendChild(grpPortee);
    tabs.appendChild(grpStatut);
    panel.appendChild(tabs);

    var list = document.createElement("div");
    list.className = "nvr-list";
    panel.appendChild(list);
    ui.list = list;

    var info = document.createElement("div");
    info.className = "nvr-info";
    panel.appendChild(info);
    ui.info = info;

    document.body.appendChild(panel);
    ui.panel = panel;

    function basculer(force, categorieForcee) {
      state.ouvert = typeof force === "boolean" ? force : !state.ouvert;
      panel.hidden = !state.ouvert;
      fab.classList.toggle("actif", state.ouvert);
      if (!state.ouvert) {
        activerPointeur(false);
        effacerPunaises();
      } else {
        if (categorieForcee) selCat.value = categorieForcee;
        if (form.hidden) ouvrirFormulaire(state.cible);
        chargerCommentaires();
      }
    }

    window.ALMANAK_OUVRIR_REVUE = function (cat) {
      basculer(true, cat || "bug");
    };

    fab.addEventListener("click", function () { basculer(); });

    document.addEventListener("mousemove", function (e) {
      if (!state.modePointeur) return;
      var t = e.target;
      if (!t || estWidgetRevue(t) || t === survolEl) return;
      if (survolEl) survolEl.classList.remove("nvr-hover");
      survolEl = t;
      survolEl.classList.add("nvr-hover");
    }, true);

    document.addEventListener("click", function (e) {
      if (!state.modePointeur) return;
      if (estWidgetRevue(e.target)) return;
      e.preventDefault();
      e.stopPropagation();
      var cibleEl = e.target;
      activerPointeur(false);
      if (!state.ouvert) basculer(true);
      ouvrirFormulaire({
        selecteur: construireSelecteur(cibleEl),
        extrait: extraireTexte(cibleEl),
      });
    }, true);

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && state.modePointeur) activerPointeur(false);
    });

    window.addEventListener("resize", function () { if (state.ouvert) dessinerPunaises(); });
    chargerCommentaires();
  }

  function tenterMontage(ses) {
    var s = ses || window.ALMANAK_SESSION;
    if (peutMonter(s)) monter(s);
  }

  window.addEventListener("almanak:session", function (ev) {
    tenterMontage(ev && ev.detail);
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { tenterMontage(); });
  } else {
    tenterMontage();
  }
})();
