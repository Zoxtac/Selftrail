// Langue, unité de température et format de l'heure.
// Le français est la langue source : les clés du dictionnaire (window.I18N, chargé avant ce fichier) sont les textes français.
(function () {
    const LOCALES = { fr: 'fr-FR', en: 'en-GB', es: 'es-ES', de: 'de-DE', it: 'it-IT', pt: 'pt-PT' };
    const KEY = 'selftrail-settings';
    const S = window.SETTINGS;
    const DICT = window.I18N || {};
    const LOCALE = LOCALES[S.lang] || LOCALES.fr;
    window.LOCALE = LOCALE;

    // --- Textes ---
    window.tr = function (key, params) {
        let text = DICT[key] || key;
        if (params) text = text.replace(/\{(\w+)\}/g, (m, k) => (k in params ? params[k] : m));
        return text;
    };

    // --- Température : enregistrée en °C, affichée et saisie dans l'unité choisie ---
    const decimal = n => {
        const s = (Math.round(n * 10) / 10).toString();
        return S.lang === 'en' ? s : s.replace('.', ',');
    };
    const parseTemp = text => {
        const m = String(text == null ? '' : text).trim().match(/^(-?\d+(?:[.,]\d+)?)\s*°?\s*([cCfF])?$/);
        if (!m) return null;
        const n = parseFloat(m[1].replace(',', '.'));
        return { n, unit: (m[2] || '').toUpperCase() };
    };
    const toCelsius = (n, unit) => (unit === 'F' ? (n - 32) * 5 / 9 : n);
    const fromCelsius = c => (S.temp_unit === 'F' ? c * 9 / 5 + 32 : c);

    // Valeur enregistrée -> texte affiché (« 7°C », « 44,6°F »). Un texte libre est conservé.
    window.fmtTemp = function (stored) {
        const p = parseTemp(stored);
        if (!p) return String(stored == null ? '' : stored).trim();
        return `${decimal(fromCelsius(toCelsius(p.n, p.unit)))}°${S.temp_unit}`;
    };
    // Valeur enregistrée -> contenu du champ de saisie (nombre dans l'unité choisie).
    window.tempToInput = function (stored) {
        const p = parseTemp(stored);
        if (!p) return String(stored == null ? '' : stored).trim();
        return decimal(fromCelsius(toCelsius(p.n, p.unit)));
    };
    // Contenu du champ de saisie (unité choisie) -> valeur enregistrée en °C.
    window.tempFromInput = function (text) {
        const p = parseTemp(text);
        if (!p) return String(text == null ? '' : text).trim();
        const c = toCelsius(p.n, p.unit || S.temp_unit);
        return (Math.round(c * 10) / 10).toString();
    };

    // --- Heure : HH:MM enregistré, affiché en 24 h (français) ou 12 h AM/PM (anglais) ---
    window.fmtTime = function (hhmm) {
        const m = String(hhmm || '').match(/^(\d{1,2}):(\d{2})/);
        if (!m || S.time_format !== 'en') return hhmm || '';
        const h = parseInt(m[1], 10);
        return `${(h % 12) || 12}:${m[2]} ${h < 12 ? 'AM' : 'PM'}`;
    };

    // --- Réglages partagés entre appareils (serveur) ---
    window.saveSettings = async function (patch) {
        const next = Object.assign({}, S, patch);
        localStorage.setItem(KEY, JSON.stringify(next));
        sessionStorage.setItem('selftrail-open-settings', '1');
        try {
            const res = await fetch('/api/settings', {
                method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(next)
            });
            if (!res.ok) throw new Error();
            localStorage.removeItem(KEY + '-dirty');
        } catch {
            localStorage.setItem(KEY + '-dirty', '1');
        }
        location.reload();
    };

    async function syncSettings() {
        if (!navigator.onLine) return;
        try {
            if (localStorage.getItem(KEY + '-dirty')) {
                const res = await fetch('/api/settings', {
                    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(S)
                });
                if (res.ok) localStorage.removeItem(KEY + '-dirty');
                return;
            }
            const res = await fetch('/api/settings');
            if (!res.ok) return;
            const remote = await res.json();
            if (['lang', 'temp_unit', 'time_format'].some(k => remote[k] && remote[k] !== S[k])) {
                localStorage.setItem(KEY, JSON.stringify(Object.assign({}, S, remote)));
                location.reload();
            }
        } catch { /* hors-ligne : les réglages locaux restent utilisés */ }
    }

    // --- Traduction du texte affiché (HTML statique et fragments générés par le JavaScript) ---
    const ATTRS = ['placeholder', 'aria-label', 'title', 'alt'];
    const SKIP = new Set(['SCRIPT', 'STYLE', 'TEXTAREA']);

    function translateText(raw) {
        const text = raw.trim();
        if (!text) return raw;
        const lead = raw.slice(0, raw.indexOf(text));
        const trail = raw.slice(lead.length + text.length);
        if (DICT[text]) return lead + DICT[text] + trail;
        // symboles ou emojis devant le texte (« ✏️ Brouillon », « ＋ Étape »)
        const m = text.match(/^([^\p{L}\p{N}]+)([\s\S]+)$/u);
        if (m && DICT[m[2]]) return lead + m[1] + DICT[m[2]] + trail;
        return raw;
    }

    function translateNode(node) {
        if (node.nodeType === Node.TEXT_NODE) {
            const parent = node.parentNode;
            if (parent && SKIP.has(parent.nodeName)) return;
            const out = translateText(node.nodeValue);
            if (out !== node.nodeValue) node.nodeValue = out;
            return;
        }
        if (node.nodeType !== Node.ELEMENT_NODE || SKIP.has(node.nodeName)) return;
        ATTRS.forEach(a => {
            if (node.hasAttribute(a)) {
                const v = node.getAttribute(a);
                const out = translateText(v);
                if (out !== v) node.setAttribute(a, out);
            }
        });
        node.childNodes.forEach(translateNode);
    }

    // --- Saisie de l'heure en AM/PM : remplace <input type="time"> (qui suit la langue de l'appareil) ---
    function enhanceTime(input) {
        if (input.dataset.t12) return;
        input.dataset.t12 = '1';
        input.style.display = 'none';
        const wrap = document.createElement('div');
        wrap.style.cssText = 'display:flex; gap:6px; flex:1; min-width:0;';
        const text = document.createElement('input');
        text.type = 'text';
        text.inputMode = 'numeric';
        text.placeholder = '2:30';
        text.maxLength = 5;
        text.style.cssText = 'flex:1; min-width:0;';
        text.setAttribute('aria-label', input.getAttribute('aria-label') || '');
        const ampm = document.createElement('select');
        ampm.setAttribute('translate', 'no');
        ampm.innerHTML = '<option value="AM">AM</option><option value="PM">PM</option>';
        ampm.style.cssText = 'width:auto; flex:0 0 auto;';
        wrap.append(text, ampm);
        input.after(wrap);
        const read = () => {
            const m = text.value.trim().match(/^(\d{1,2})(?::?(\d{2}))?$/);
            if (!m) return '';
            let h = parseInt(m[1], 10);
            const mn = m[2] || '00';
            if (h < 1 || h > 12 || parseInt(mn, 10) > 59) return '';
            h = (h % 12) + (ampm.value === 'PM' ? 12 : 0);
            return `${String(h).padStart(2, '0')}:${mn}`;
        };
        Object.defineProperty(input, 'value', {
            get: read,
            set(v) {
                const m = String(v || '').match(/^(\d{1,2}):(\d{2})/);
                if (!m) { text.value = ''; ampm.value = 'AM'; return; }
                const h = parseInt(m[1], 10);
                text.value = `${(h % 12) || 12}:${m[2]}`;
                ampm.value = h < 12 ? 'AM' : 'PM';
            }
        });
    }
    function enhanceAllTimes() {
        if (S.time_format === 'en') document.querySelectorAll('input[type="time"]:not([data-t12])').forEach(enhanceTime);
    }

    document.addEventListener('DOMContentLoaded', () => {
        syncSettings();
        if (S.time_format === 'en') {
            enhanceAllTimes();
            new MutationObserver(enhanceAllTimes).observe(document.body, { childList: true, subtree: true });
        }
        if (S.lang === 'fr') return;
        document.title = tr(document.title);
        translateNode(document.body);
        const observer = new MutationObserver(records => {
            records.forEach(r => {
                if (r.type === 'attributes') translateNode(r.target);
                else r.addedNodes.forEach(translateNode);
            });
            observer.takeRecords();
        });
        observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ATTRS });
    });
})();
