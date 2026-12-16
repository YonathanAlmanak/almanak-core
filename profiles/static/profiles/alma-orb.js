/* Alma — contrôleur universel de l'orb « Parler avec Alma » (neovillage.org & almanak.neovillage.org)
 * - Sur neovillage.org/accueil/ (où x-dc rend déjà l'orb et [data-alma-body]), hydrate
 *   directement le panneau existant sans jamais créer de doublon.
 * - Sur toutes les autres pages (neovillage.org/* et almanak.neovillage.org/*), injecte
 *   automatiquement le même orb flottant en bas à droite et son panneau responsive.
 * - Ne s'injecte jamais dans un iframe (ex. carte embarquée).
 */
(function () {
  "use strict";
  if (window.self !== window.top) return;
  if (window.__almaWidgetInit) return;
  window.__almaWidgetInit = true;

  var isLocal = location.hostname === "localhost" || location.hostname === "127.0.0.1";
  var API_BASE = (typeof window.ALMA_API_BASE === "string"
    ? window.ALMA_API_BASE
    : (isLocal ? "http://127.0.0.1:8000" : "https://almanak.neovillage.org")
  ).replace(/\/+$/, "");
  var INSCRIPTION_URL = "https://almanak.neovillage.org/inscription/";

  var CONSENT_TEXT =
    "J'accepte que Néovillage conserve mon nom, mon village et mon contact (si fourni) uniquement pour me recontacter au sujet du projet. Aucune revente ni partage tiers.";

  // Styles scopés exclusivement sous .alma-w (hérite du thème clair/sombre de la page via var(--c-*))
  var style = document.createElement("style");
  style.textContent = [
    ".alma-w{display:flex;flex-direction:column;gap:10px;min-height:0;flex:1;color:var(--c-1f1b16,#1f1b16);font-family:var(--fb,'Hanken Grotesk'),system-ui,sans-serif}",
    ".alma-w *{box-sizing:border-box}",
    ".alma-msgs{flex:1;min-height:110px;max-height:330px;overflow-y:auto;display:flex;flex-direction:column;gap:8px;padding-right:2px}",
    "[data-alma-panel='mobile'] .alma-msgs{max-height:none}",
    ".alma-intro{margin:0;font:400 18px/1.35 var(--fh,'Cormorant Garamond'),serif;color:var(--c-1f1b16,#1f1b16)}",
    "[data-alma-panel='mobile'] .alma-intro{font-size:22px}",
    ".alma-msg{max-width:88%;padding:9px 12px;border-radius:14px;font-size:14px;line-height:1.45;white-space:pre-wrap;word-wrap:break-word}",
    ".alma-msg.alma{align-self:flex-start;background:var(--c-f4ede1,#f4ede1);border:1px solid var(--c-d6c9b2,#d6c9b2);color:var(--c-1f1b16,#1f1b16);border-bottom-left-radius:4px}",
    ".alma-msg.alma a{color:var(--c-8a4a2b,#8a4a2b);text-decoration:underline;text-underline-offset:2px;word-break:break-word}",
    ".alma-msg.user{align-self:flex-end;background:var(--c-b0643f,#b0643f);color:#faf6ee;border-bottom-right-radius:4px}",
    ".alma-msg.typing{font-style:italic;color:var(--c-8a7058,#8a7058)}",
    ".alma-chips{display:flex;flex-wrap:wrap;gap:6px}",
    ".alma-chip{font-size:12.5px;padding:7px 12px;border:1px solid var(--c-cdbfa6,#cdbfa6);border-radius:999px;background:transparent;color:var(--c-1f1b16,#1f1b16);cursor:pointer;white-space:nowrap;text-decoration:none;display:inline-flex;align-items:center}",
    ".alma-chip:hover{border-color:var(--c-b0643f,#b0643f);color:var(--c-8a4a2b,#8a4a2b)}",
    ".alma-chip.primaire{background:var(--c-b0643f,#b0643f);border-color:var(--c-b0643f,#b0643f);color:#faf6ee;font-weight:600}",
    ".alma-chip.primaire:hover{opacity:.92;color:#faf6ee}",
    "[data-alma-panel='mobile'] .alma-chip{min-height:42px;font-size:14.5px;padding:8px 14px}",
    ".alma-lead{padding:12px;border-radius:14px;border:1px solid var(--c-b0643f,#b0643f);background:var(--c-f4ede1,#f4ede1);display:flex;flex-direction:column;gap:8px}",
    ".alma-lead h4{margin:0;font:500 17px/1.2 var(--fh,'Cormorant Garamond'),serif;color:var(--c-1f1b16,#1f1b16)}",
    ".alma-lead input,.alma-lead textarea{width:100%;padding:8px 10px;border:1px solid var(--c-cdbfa6,#cdbfa6);border-radius:10px;font:14px/1.35 var(--fb,'Hanken Grotesk'),sans-serif;background:var(--c-faf6ee,#faf6ee);color:var(--c-1f1b16,#1f1b16)}",
    ".alma-lead .hp{position:absolute;left:-9999px;opacity:0;height:0;width:0}",
    ".alma-consent{display:flex;align-items:flex-start;gap:8px;font-size:11.5px;line-height:1.35;color:var(--c-6b4f3a,#6b4f3a);cursor:pointer}",
    ".alma-consent input{width:auto;margin-top:2px;accent-color:var(--c-b0643f,#b0643f)}",
    ".alma-btn{border:0;border-radius:999px;padding:9px 14px;background:var(--c-b0643f,#b0643f);color:#faf6ee;font:600 13.5px/1.2 var(--fb,'Hanken Grotesk'),sans-serif;cursor:pointer}",
    ".alma-btn:disabled{opacity:.55;cursor:not-allowed}",
    ".alma-err{margin:0;font-size:12.5px;color:#9a2c1c}",
    ".alma-ok{margin:0;font-size:13.5px;font-weight:600;color:var(--c-1f1b16,#1f1b16)}",
    ".alma-bar{display:flex;gap:8px;border-top:1px solid var(--c-d6c9b2,#d6c9b2);padding-top:10px;flex:none}",
    ".alma-bar input{flex:1;min-width:0;min-height:40px;padding:0 14px;border:1px solid var(--c-cdbfa6,#cdbfa6);border-radius:999px;background:var(--c-f4ede1,#f4ede1);color:var(--c-1f1b16,#1f1b16);font:14px var(--fb,'Hanken Grotesk'),sans-serif;outline:none}",
    "[data-alma-panel='mobile'] .alma-bar input{min-height:48px;font-size:16px}",
    ".alma-bar input:focus{border-color:var(--c-b0643f,#b0643f)}",
    ".alma-bar button{flex:none;border:0;border-radius:999px;padding:0 14px;background:var(--c-b0643f,#b0643f);color:#faf6ee;font:600 13.5px/1 var(--fb,'Hanken Grotesk'),sans-serif;cursor:pointer}",
    ".alma-bar button:disabled{opacity:.5;cursor:not-allowed}",
    ".alma-foot{margin-top:-4px;font-size:11px;letter-spacing:.03em;color:var(--c-8a7058,#8a7058);text-align:center}",
    /* Orb flottant universel (injecté automatiquement sur toutes les pages hors x-dc) */
    ".alma-orb-wrap{position:fixed;right:max(18px,env(safe-area-inset-right));bottom:calc(18px + env(safe-area-inset-bottom));z-index:210;display:flex;flex-direction:column;align-items:flex-end;gap:12px;font-family:var(--fb,'Work Sans','Hanken Grotesk',system-ui,sans-serif)}",
    ".alma-orb-btn{width:48px;height:48px;border-radius:50%;border:1px solid var(--c-cdbfa6,#cdbfa6);background:var(--c-faf6ee,#faf6ee);box-shadow:0 4px 16px rgba(60,40,20,.16);display:grid;place-items:center;padding:0;cursor:pointer;transition:transform .18s ease,box-shadow .18s ease}",
    ".alma-orb-btn:hover,.alma-orb-btn:focus-visible{transform:translateY(-2px);box-shadow:0 8px 22px rgba(60,40,20,.22);outline:2px solid var(--c-b0643f,#b0643f);outline-offset:2px}",
    ".alma-orb-dot{width:11px;height:11px;border-radius:50%;background:var(--c-b0643f,#b0643f);box-shadow:0 0 0 4px rgba(176,100,63,.22);display:block;animation:almaOrbPulse 2.8s ease-in-out infinite}",
    "@keyframes almaOrbPulse{0%,100%{box-shadow:0 0 0 4px rgba(176,100,63,.22)}50%{box-shadow:0 0 0 8px rgba(176,100,63,.08)}}",
    "@media (prefers-reduced-motion:reduce){.alma-orb-dot{animation:none}}",
    ".alma-orb-panel{width:min(360px,calc(100vw - 28px));max-height:min(560px,calc(100dvh - 48px));border-radius:20px;background:var(--c-faf6ee,#faf6ee);border:1px solid var(--c-cdbfa6,#cdbfa6);box-shadow:0 14px 42px rgba(40,26,16,.2);padding:18px;display:flex;flex-direction:column;gap:12px;color:var(--c-1f1b16,#1f1b16);animation:almaOrbIn .22s ease-out}",
    ".alma-orb-panel[hidden]{display:none}",
    ".alma-orb-head{display:flex;justify-content:space-between;align-items:center;gap:10px;flex:none}",
    ".alma-orb-title{display:flex;align-items:center;gap:10px;font:500 20px/1.15 var(--fh,'Fraunces','Cormorant Garamond',Georgia,serif);color:var(--c-1f1b16,#1f1b16)}",
    ".alma-orb-close{width:36px;height:36px;border-radius:50%;border:1px solid var(--c-cdbfa6,#cdbfa6);background:transparent;color:var(--c-6b4f3a,#6b4f3a);font-size:20px;line-height:1;display:grid;place-items:center;padding:0;cursor:pointer}",
    ".alma-orb-close:hover{color:var(--c-1f1b16,#1f1b16);border-color:var(--c-b0643f,#b0643f)}",
    "@keyframes almaOrbIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}",
    "@media (max-width:640px){.alma-orb-panel{position:fixed;inset:0;width:100%;max-height:none;border-radius:0;border:0;padding:calc(12px + env(safe-area-inset-top)) 18px calc(18px + env(safe-area-inset-bottom));z-index:220}.alma-orb-panel .alma-msgs{max-height:none}.alma-orb-panel .alma-bar input{min-height:46px;font-size:16px}.alma-orb-close{width:44px;height:44px;font-size:22px}}"
  ].join("\n");
  document.head.appendChild(style);

  // État conservé même si on ferme puis rouvre la bulle
  var state = {
    messages: [], // {role: 'user'|'alma', text: string}
    formulaireOuvert: false,
    leadEnvoye: false,
    leadConfirmation: "",
    enCours: false,
  };

  // Rend les liens Markdown [texte](https://...) et les URLs nues https://... cliquables (zéro innerHTML, zéro XSS)
  function appendRichText(parent, texte) {
    var re = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>)"'\]]+)/g;
    var last = 0;
    var match;
    while ((match = re.exec(texte)) !== null) {
      if (match.index > last) {
        parent.appendChild(document.createTextNode(texte.slice(last, match.index)));
      }
      var label, clean, trail = "";
      if (match[2]) {
        clean = match[2].replace(/[.,;:!?]+$/, "");
        label = match[1].replace(/^https?:\/\//, "");
      } else {
        var raw = match[3];
        clean = raw.replace(/[.,;:!?)\]]+$/, "");
        trail = raw.slice(clean.length);
        label = clean.replace(/^https?:\/\//, "");
      }
      var a = document.createElement("a");
      a.href = clean;
      a.textContent = label;
      if (clean.indexOf(location.origin) !== 0) {
        a.target = "_blank";
        a.rel = "noopener";
      }
      parent.appendChild(a);
      if (trail) parent.appendChild(document.createTextNode(trail));
      last = match.index + match[0].length;
    }
    if (last < texte.length) {
      parent.appendChild(document.createTextNode(texte.slice(last)));
    }
  }

  function renderAll(container) {
    container.innerHTML = "";
    var root = document.createElement("div");
    root.className = "alma-w";

    var msgs = document.createElement("div");
    msgs.className = "alma-msgs";
    msgs.setAttribute("aria-live", "polite");

    var intro = document.createElement("p");
    intro.className = "alma-intro";
    var ses = window.ALMANAK_SESSION && window.ALMANAK_SESSION.connecte ? window.ALMANAK_SESSION : null;
    intro.textContent = ses
      ? ("Bonjour " + (ses.prenom || "") + ", contente de te retrouver au café du village ! Comment puis-je t’aider sur Néovillage aujourd’hui ?")
      : "Bienvenue au café du village ! Je suis Alma, l’IA d’accueil de Néovillage. Comment tu t’appelles, de quel village viens-tu, et qu’est-ce qui t’amène par ici aujourd’hui ?";
    msgs.appendChild(intro);

    state.messages.forEach(function (m) {
      var d = document.createElement("div");
      d.className = "alma-msg " + m.role;
      if (m.role === "alma") {
        appendRichText(d, m.text);
      } else {
        d.textContent = m.text;
      }
      msgs.appendChild(d);
    });

    if (state.enCours) {
      var t = document.createElement("div");
      t.className = "alma-msg alma" + (state.streamText ? "" : " typing");
      t.setAttribute("data-alma-stream", "1");
      t.textContent = state.streamText || "Alma réfléchit…";
      msgs.appendChild(t);
    }

    if (state.leadEnvoye) {
      var okBox = document.createElement("div");
      okBox.className = "alma-lead";
      var okP = document.createElement("p");
      okP.className = "alma-ok";
      okP.textContent = state.leadConfirmation;
      okBox.appendChild(okP);
      var okLink = document.createElement("a");
      okLink.className = "alma-chip primaire";
      okLink.href = INSCRIPTION_URL;
      okLink.textContent = "Créer mon compte gratuit →";
      okBox.appendChild(okLink);
      msgs.appendChild(okBox);
    } else if (state.formulaireOuvert) {
      msgs.appendChild(buildLeadForm(container));
    }

    root.appendChild(msgs);

    // Boutons d'amorce : adaptés selon que la personne est déjà membre connecté ou visiteur
    var chips = document.createElement("div");
    chips.className = "alma-chips";
    var chipList = ses ? [
      { label: "Ouvrir mon Almanak →", href: (ses.liens && ses.liens.almanak) || "https://almanak.neovillage.org/profil/", primaire: true },
      { label: "Micro Ouvert", href: (ses.liens && ses.liens.micro_ouvert) || "https://almanak.neovillage.org/questions/" },
      { label: "Quoi de neuf au village ?", q: "Quelles sont les rubriques principales sur neovillage.org ?" },
    ] : [
      { label: "Dans mon village", q: "Je viens découvrir ce qui se passe dans mon village." },
      { label: "À la découverte", q: "C'est quoi Néovillage et Almanak ?" },
      { label: "Créer mon compte gratuit →", href: INSCRIPTION_URL, primaire: true },
      { label: "Laisser mon nom et village", action: "lead" },
    ];
    chipList.forEach(function (c) {
      if (c.action === "lead" && (state.formulaireOuvert || state.leadEnvoye)) return;
      if (c.href) {
        var a = document.createElement("a");
        a.className = "alma-chip" + (c.primaire ? " primaire" : "");
        a.href = c.href;
        a.textContent = c.label;
        chips.appendChild(a);
        return;
      }
      var b = document.createElement("button");
      b.type = "button";
      b.className = "alma-chip";
      b.textContent = c.label;
      b.addEventListener("click", function () {
        if (c.action === "lead") {
          state.formulaireOuvert = true;
          renderAll(container);
        } else {
          envoyer(c.q, container);
        }
      });
      chips.appendChild(b);
    });
    if (chips.children.length) root.appendChild(chips);

    // Barre de saisie
    var bar = document.createElement("form");
    bar.className = "alma-bar";
    var inp = document.createElement("input");
    inp.type = "text";
    inp.maxLength = 500;
    inp.placeholder = "Écrire…";
    inp.autocomplete = "off";
    inp.disabled = state.enCours;
    var btn = document.createElement("button");
    btn.type = "submit";
    btn.textContent = "Envoyer";
    btn.disabled = state.enCours;
    bar.appendChild(inp);
    bar.appendChild(btn);
    bar.addEventListener("submit", function (e) {
      e.preventDefault();
      envoyer(inp.value, container);
    });
    root.appendChild(bar);

    var foot = document.createElement("div");
    foot.className = "alma-foot";
    foot.textContent = "Alma · IA souveraine d’accueil";
    root.appendChild(foot);

    container.appendChild(root);
    msgs.scrollTop = msgs.scrollHeight;
  }

  function buildLeadForm(container) {
    var form = document.createElement("form");
    form.className = "alma-lead";
    form.innerHTML =
      "<h4>Enregistrer mon profil d’accueil</h4>" +
      '<input name="nom" type="text" required minlength="2" maxlength="150" placeholder="Ton prénom et nom *" />' +
      '<input name="village" type="text" required minlength="2" maxlength="150" placeholder="Ton village ou ta ville *" />' +
      '<input name="contact" type="text" maxlength="200" placeholder="Courriel ou téléphone (optionnel)" />' +
      '<textarea name="message" rows="2" maxlength="600" placeholder="Tes passions, tes projets, ce que tu aimerais bâtir (optionnel)"></textarea>' +
      '<input class="hp" name="site_web" type="text" tabindex="-1" autocomplete="off" />' +
      '<label class="alma-consent"><input name="consentement" type="checkbox" required /><span>' + CONSENT_TEXT + "</span></label>" +
      '<p class="alma-err" hidden></p>' +
      '<button class="alma-btn" type="submit">Enregistrer mon profil</button>';

    // Pré-remplit le champ profil avec ce que le visiteur a déjà raconté à Alma (modifiable avant envoi)
    var notesVisiteur = state.messages
      .filter(function (m) { return m.role === "user"; })
      .map(function (m) { return m.text; })
      .join(" · ")
      .slice(0, 580);
    if (notesVisiteur) {
      form.message.value = notesVisiteur;
    }

    var errEl = form.querySelector(".alma-err");
    var subBtn = form.querySelector("button[type=submit]");

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      errEl.hidden = true;
      subBtn.disabled = true;
      subBtn.textContent = "Enregistrement…";
      var payload = {
        nom: form.nom.value.trim(),
        village: form.village.value.trim(),
        contact: form.contact.value.trim(),
        message: form.message.value.trim(),
        site_web: form.site_web.value,
        consentement_loi25: form.consentement.checked,
        page_origine: location.href,
      };
      fetch(API_BASE + "/api/alma/lead/", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          if (!res.ok || !res.d.ok) {
            errEl.textContent = (res.d && res.d.erreur) || "Impossible d'enregistrer pour l'instant.";
            errEl.hidden = false;
            subBtn.disabled = false;
            subBtn.textContent = "Confirmer mon inscription";
            return;
          }
          state.leadEnvoye = true;
          state.formulaireOuvert = false;
          state.leadConfirmation = res.d.message;
          renderAll(container);
        })
        .catch(function () {
          errEl.textContent = "Connexion impossible pour l'instant. Tu peux aussi écrire à info@neovillage.org.";
          errEl.hidden = false;
          subBtn.disabled = false;
          subBtn.textContent = "Confirmer mon inscription";
        });
    });

    return form;
  }

  function majBulleStream() {
    document.querySelectorAll("[data-alma-stream]").forEach(function (el) {
      el.classList.remove("typing");
      el.textContent = state.streamText;
      if (el.parentNode) el.parentNode.scrollTop = el.parentNode.scrollHeight;
    });
  }

  function envoyer(texte, container) {
    texte = (texte || "").trim();
    if (!texte || state.enCours) return;
    var hist = state.messages.slice(-8).map(function (m) {
      return { role: m.role === "user" ? "user" : "assistant", content: m.text };
    });
    state.messages.push({ role: "user", text: texte });
    state.enCours = true;
    state.streamText = "";
    renderAll(container);

    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 45000) : null;
    var reponseFinale = null;

    function traiterJson(data) {
      if (timer) clearTimeout(timer);
      var rep = (data && (data.reponse || data.erreur)) || "Tu peux laisser ton nom et ton village juste ici !";
      reponseFinale = rep;
      state.messages.push({ role: "alma", text: rep });
      if (data && data.proposer_formulaire && !state.leadEnvoye) {
        state.formulaireOuvert = true;
      }
    }

    fetch(API_BASE + "/api/alma/accueil/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "text/event-stream, application/json" },
      body: JSON.stringify({ message: texte, historique: hist, page_origine: location.pathname, stream: true }),
      signal: ctrl ? ctrl.signal : undefined,
    })
      .then(function (r) {
        var ct = (r.headers && r.headers.get("content-type")) || "";
        if (ct.indexOf("text/event-stream") === -1 || !r.body || !r.body.getReader) {
          return r.json().then(traiterJson);
        }
        var reader = r.body.getReader();
        var decoder = new TextDecoder("utf-8");
        var tampon = "";
        var doneData = null;

        function consommerBloc(bloc) {
          var ev = "";
          var dataLines = [];
          bloc.split("\n").forEach(function (ligne) {
            if (ligne.indexOf("event:") === 0) ev = ligne.slice(6).trim();
            else if (ligne.indexOf("data:") === 0) dataLines.push(ligne.slice(5).trim());
          });
          if (!dataLines.length) return;
          try {
            var obj = JSON.parse(dataLines.join("\n"));
            if (ev === "done") {
              doneData = obj;
            } else if (obj && typeof obj.delta === "string" && obj.delta) {
              if (timer) { clearTimeout(timer); timer = null; }
              state.streamText += obj.delta;
              majBulleStream();
            }
          } catch (_) { /* ignore malformed chunk */ }
        }

        function lireSuite() {
          return reader.read().then(function (res) {
            if (res.value) {
              tampon += decoder.decode(res.value, { stream: !res.done });
              var sep;
              while ((sep = tampon.indexOf("\n\n")) !== -1) {
                consommerBloc(tampon.slice(0, sep));
                tampon = tampon.slice(sep + 2);
              }
            }
            if (res.done) {
              if (tampon.trim()) consommerBloc(tampon);
              if (doneData) {
                traiterJson(doneData);
              } else if (state.streamText.trim()) {
                traiterJson({ ok: true, reponse: state.streamText.trim() });
              } else {
                throw new Error("Flux vide");
              }
              return;
            }
            return lireSuite();
          });
        }
        return lireSuite();
      })
      .catch(function () {
        if (timer) clearTimeout(timer);
        if (reponseFinale) return;
        if (state.streamText && state.streamText.trim().length >= 20) {
          state.messages.push({ role: "alma", text: state.streamText.trim() });
          return;
        }
        state.messages.push({
          role: "alma",
          text: "Mon moteur de discussion fait une courte pause. Tu peux déjà me laisser ton nom et ton village juste ici pour qu'on reste en lien.",
        });
        if (!state.leadEnvoye) state.formulaireOuvert = true;
      })
      .finally(function () {
        state.enCours = false;
        state.streamText = "";
        var actifs = document.querySelectorAll("[data-alma-body]");
        if (actifs.length) {
          actifs.forEach(function (el) { renderAll(el); });
        } else {
          renderAll(container);
        }
      });
  }

  var mounted = new WeakSet();

  function hydrater() {
    document.querySelectorAll("[data-alma-body]").forEach(function (el) {
      // Ne jamais toucher le gabarit brut <sc-if> avant que x-dc/React ne le compile
      if (el.closest("sc-if")) return;
      if (mounted.has(el)) return;
      mounted.add(el);
      renderAll(el);
    });
  }

  function monterOrbAutonome() {
    // Sur neovillage.org/accueil/ (x-dc) ou si un orb/panneau Alma existe déjà, ne jamais dupliquer
    if (document.querySelector("x-dc, [data-alma-body], [data-alma-panel], [aria-label='Parler avec Alma']")) {
      return;
    }
    if (!document.body) return;

    var wrap = document.createElement("div");
    wrap.className = "alma-orb-wrap";
    wrap.setAttribute("data-alma-auto", "1");

    var panel = document.createElement("div");
    panel.className = "alma-orb-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "Parler avec Alma");
    panel.hidden = true;

    var head = document.createElement("div");
    head.className = "alma-orb-head";
    var titleWrap = document.createElement("div");
    titleWrap.className = "alma-orb-title";
    var dotHead = document.createElement("span");
    dotHead.className = "alma-orb-dot";
    dotHead.style.animation = "none";
    dotHead.setAttribute("aria-hidden", "true");
    var titleTxt = document.createElement("span");
    titleTxt.textContent = "Parler avec Alma";
    titleWrap.appendChild(dotHead);
    titleWrap.appendChild(titleTxt);

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "alma-orb-close";
    closeBtn.setAttribute("aria-label", "Fermer");
    closeBtn.textContent = "×";
    head.appendChild(titleWrap);
    head.appendChild(closeBtn);

    var body = document.createElement("div");
    body.setAttribute("data-alma-body", "auto");
    body.style.cssText = "display:flex;flex-direction:column;gap:10px;min-height:0;flex:1";

    panel.appendChild(head);
    panel.appendChild(body);

    var orbBtn = document.createElement("button");
    orbBtn.type = "button";
    orbBtn.className = "alma-orb-btn";
    orbBtn.setAttribute("aria-label", "Parler avec Alma");
    orbBtn.setAttribute("title", "Parler avec Alma");
    orbBtn.setAttribute("aria-expanded", "false");
    var dot = document.createElement("span");
    dot.className = "alma-orb-dot";
    dot.setAttribute("aria-hidden", "true");
    orbBtn.appendChild(dot);

    function setOpen(open) {
      panel.hidden = !open;
      orbBtn.hidden = open;
      orbBtn.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) {
        renderAll(body);
        var inp = body.querySelector("input[type='text']");
        if (inp) setTimeout(function () { inp.focus(); }, 40);
      } else {
        orbBtn.focus();
      }
    }

    orbBtn.addEventListener("click", function () { setOpen(true); });
    closeBtn.addEventListener("click", function () { setOpen(false); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !panel.hidden) setOpen(false);
    });

    wrap.appendChild(panel);
    wrap.appendChild(orbBtn);
    document.body.appendChild(wrap);
    mounted.add(body);
  }

  function demarrer() {
    monterOrbAutonome();
    hydrater();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", demarrer);
  } else {
    demarrer();
  }
  var obs = new MutationObserver(hydrater);
  obs.observe(document.documentElement, { childList: true, subtree: true });
  window.addEventListener("almanak:session", function () {
    document.querySelectorAll("[data-alma-body]").forEach(function (el) {
      if (el.closest("sc-if")) return;
      renderAll(el);
    });
  });
})();
