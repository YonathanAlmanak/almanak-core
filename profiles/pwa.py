"""Endpoints PWA iOS/Safari pour Micro Ouvert.

Principes de sécurité du Service Worker :
- Liste blanche stricte : seules les ressources publiques statiques de l'enveloppe PWA
  (icônes `/static/pwa/`, `/apple-touch-icon.png` et la page statique `/offline/`) peuvent
  entrer dans Cache Storage.
- Zéro mise en cache de pages privées, sessions authentifiées, réponses avec cookie ou
  `Cache-Control: private` / `no-store`, API personnelles (`/api/`), médias protégés
  (`/micro-ouvert/media/`, `/media/`, `/depots/`), ni aucune navigation HTML authentifiée.
"""
import json
from pathlib import Path

from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.views.decorators.http import require_GET

PWA_CACHE_VERSION = "micro-ouvert-pwa-v2"
_DOSSIER_ICONES = Path(__file__).resolve().parent / "static" / "pwa"


def _url_statique(chemin_relatif):
    """Résout une URL statique même si collectstatic n'a pas encore tourné en dev local."""
    try:
        return static(chemin_relatif)
    except ValueError:
        return f"/static/{chemin_relatif}"


@require_GET
def manifest_webmanifest(request):
    """Manifeste Web App pour l'installation autonome sur iPhone (Safari) et mobile."""
    donnees = {
        "id": "/questions/",
        "name": "Micro Ouvert",
        "short_name": "Micro Ouvert",
        "description": "NeoVillage — Le village prend la parole. S'entraîner à l'intelligence collective.",
        "lang": "fr-CA",
        "dir": "ltr",
        "start_url": "/questions/",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait-primary",
        "theme_color": "#2E4A33",
        "background_color": "#efece0",
        "icons": [
            {
                "src": _url_statique("pwa/icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": _url_statique("pwa/icon-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": _url_statique("pwa/icon-512-maskable.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    resp = HttpResponse(
        json.dumps(donnees, ensure_ascii=False, indent=2),
        content_type="application/manifest+json; charset=utf-8",
    )
    resp["Cache-Control"] = "public, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@require_GET
def apple_touch_icon(request):
    """Sert apple-touch-icon.png (180x180) à la racine pour Safari iOS."""
    chemin = _DOSSIER_ICONES / "apple-touch-icon.png"
    if not chemin.is_file():
        raise Http404
    resp = FileResponse(chemin.open("rb"), content_type="image/png")
    resp["Cache-Control"] = "public, max-age=86400"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@require_GET
def offline_page(request):
    """Page hors-ligne statique publique : aucune donnée utilisateur, aucune session, aucun CSRF."""
    resp = render(request, "pwa/offline.html")
    resp["Cache-Control"] = "public, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@require_GET
def service_worker(request):
    """Service Worker à portée `/` : cache strictement borné aux assets PWA publics."""
    assets_publics = [
        "/offline/",
        "/apple-touch-icon.png",
        _url_statique("pwa/icon-192.png"),
        _url_statique("pwa/icon-512.png"),
    ]
    js = f"""/* Service Worker Micro Ouvert — {PWA_CACHE_VERSION}
 * Politique stricte de confidentialité :
 * - Ne met JAMAIS en cache de pages privées, sessions authentifiées, API (/api/),
 *   médias protégés (/micro-ouvert/media/, /media/, /depots/), formulaires CSRF ou
 *   réponses marquées private / no-store / Set-Cookie.
 * - Met en cache uniquement les icônes publiques PWA et la page statique /offline/.
 */
const CACHE_NAME = {json.dumps(PWA_CACHE_VERSION)};
const OFFLINE_URL = '/offline/';
const PRECACHE_ASSETS = {json.dumps(assets_publics)};

const PREFIXES_INTERDITS = [
  '/api/',
  '/micro-ouvert/media/',
  '/media/',
  '/depots/',
  '/depot/',
  '/profil/',
  '/reglages/',
  '/messages/',
  '/notifications/',
  '/voutes/',
  '/mes-droits/',
  '/pionniers/',
  '/parvis/',
  '/inviter/',
  '/revue/',
  '/admin/',
  '/admin-bidoo/',
  '/super-admin/',
  '/carte/',
  '/inscription/',
  '/activer-profil/',
  '/connexion/',
  '/deconnexion/',
  '/rejoindre/',
  '/onboarding/',
  '/questions/',
  '/p/'
];

const NAVIGATION_RESEAU_DIRECT = [
  '/super-admin/',
  '/admin/',
  '/admin-bidoo/',
  '/connexion/',
  '/deconnexion/',
  '/inscription/',
  '/activer-profil/'
];

function estCheminInterdit(pathname) {{
  return PREFIXES_INTERDITS.some(function (prefixe) {{
    return pathname === prefixe || pathname.startsWith(prefixe);
  }});
}}

function estAssetPwaPublic(pathname) {{
  return (
    pathname === OFFLINE_URL ||
    pathname === '/apple-touch-icon.png' ||
    pathname.startsWith('/static/pwa/')
  );
}}

function reponseCacheablePublique(response) {{
  if (!response || !response.ok || response.type !== 'basic') return false;
  if (response.headers.get('Set-Cookie')) return false;
  const cc = (response.headers.get('Cache-Control') || '').toLowerCase();
  if (cc.includes('private') || cc.includes('no-store')) return false;
  return true;
}}

self.addEventListener('install', function (event) {{
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(function (cache) {{ return cache.addAll(PRECACHE_ASSETS); }})
      .then(function () {{ return self.skipWaiting(); }})
  );
}});

self.addEventListener('activate', function (event) {{
  event.waitUntil(
    caches.keys()
      .then(function (cles) {{
        return Promise.all(
          cles.filter(function (c) {{ return c !== CACHE_NAME; }})
              .map(function (c) {{ return caches.delete(c); }})
        );
      }})
      .then(function () {{ return self.clients.claim(); }})
  );
}});

self.addEventListener('message', function (event) {{
  if (event.data && event.data.type === 'SKIP_WAITING') {{
    self.skipWaiting();
  }}
}});

self.addEventListener('fetch', function (event) {{
  const req = event.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Routes d'authentification et d'administration : laissées directement au navigateur (zéro interception SW).
  if (NAVIGATION_RESEAU_DIRECT.some(function (p) {{ return url.pathname === p || url.pathname.startsWith(p); }})) {{
    return;
  }}

  // Navigations HTML : TOUJOURS réseau uniquement (zéro mise en cache de pages/sessions),
  // avec repli vers la page publique /offline/ uniquement si le réseau est coupé.
  if (req.mode === 'navigate') {{
    event.respondWith(
      fetch(req).catch(function () {{
        return caches.match(OFFLINE_URL).then(function (rep) {{
          return rep || new Response('Hors connexion.', {{
            status: 503,
            headers: {{ 'Content-Type': 'text/plain; charset=utf-8' }}
          }});
        }});
      }})
    );
    return;
  }}

  // Défense en profondeur : ne jamais intercepter ni mettre en cache les chemins privés/API/médias.
  if (estCheminInterdit(url.pathname)) return;
  if (!estAssetPwaPublic(url.pathname)) return;
  if (req.headers.get('Authorization')) return;

  event.respondWith(
    caches.match(req).then(function (enCache) {{
      if (enCache) return enCache;
      return fetch(req).then(function (repReseau) {{
        if (reponseCacheablePublique(repReseau)) {{
          const copie = repReseau.clone();
          caches.open(CACHE_NAME).then(function (cache) {{ cache.put(req, copie); }});
        }}
        return repReseau;
      }});
    }})
  );
}});
"""
    resp = HttpResponse(js, content_type="application/javascript; charset=utf-8")
    resp["Service-Worker-Allowed"] = "/"
    resp["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp
