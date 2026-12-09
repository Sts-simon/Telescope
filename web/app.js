/* Pilotage local du télescope GoTo — sans dépendance, sans build. */
(function () {
  'use strict';

  /* Rythme de rafraîchissement : rapide quand quelque chose bouge, lent au
     repos, quasi nul quand l'onglet est en arrière-plan. L'horloge, elle, est
     interpolée localement chaque seconde (voir `tickClock`). */
  var POLL_BUSY_MS = 800;
  var POLL_IDLE_MS = 1500;
  var POLL_HIDDEN_MS = 5000;   // plancher quand l'onglet est masqué
  var REQUEST_TIMEOUT_MS = 6000;
  var SEARCH_DEBOUNCE_MS = 250;
  var IMAGE_EVERY_N_POLLS = 5;
  var MSG_TIMEOUT_MS = 9000;

  var STATE_LABELS = {
    BOOT: 'Initialisation',
    IDLE: 'Prêt',
    HOMING: 'Référencement',
    GOTO: 'Pointage',
    SETTLING: 'Stabilisation',
    ALIGN: 'Alignement',
    TRACKING: 'Suivi',
    SESSION: 'Acquisition',
    ERROR: 'Erreur',
    ESTOP: 'Arrêt d’urgence'
  };

  var TYPE_LABELS = {
    galaxy: 'Galaxie',
    open_cluster: 'Amas ouvert',
    globular_cluster: 'Amas globulaire',
    nebula: 'Nébuleuse',
    planetary_nebula: 'Nébuleuse planétaire',
    supernova_remnant: 'Rémanent de supernova',
    double_star: 'Étoile double',
    star: 'Étoile',
    planet: 'Planète',
    moon: 'Lune',
    other: 'Objet'
  };

  var state = null;
  var selectedId = null;
  var lastErrorsKey = '';
  var lastResultsKey = '';
  var lastFramesKey = '';
  var pollCount = 0;
  var polling = false;
  var pollTimer = null;
  var msgTimer = null;
  var searchTimer = null;
  var clockBaseMs = null;
  var clockBaseAt = 0;
  var siteValid = false;
  var networkDown = false;

  function $(id) { return document.getElementById(id); }

  function setText(id, value) {
    var el = typeof id === 'string' ? $(id) : id;
    if (!el) return;
    var text = (value === null || value === undefined) ? '—' : String(value);
    if (el.textContent !== text) el.textContent = text;
  }

  function setHidden(id, hidden) {
    var el = typeof id === 'string' ? $(id) : id;
    if (!el) return;
    if (hidden) el.setAttribute('hidden', '');
    else el.removeAttribute('hidden');
  }

  function setDisabled(id, disabled) {
    var el = $(id);
    if (el) el.disabled = !!disabled;
  }

  function mark(el, good) {
    if (!el) return;
    el.className = good ? 'good' : 'bad';
  }

  /* ---------- Formatage ---------- */

  function fr(value, digits) {
    if (typeof value !== 'number' || !isFinite(value)) return '—';
    return value.toFixed(digits).replace('.', ',');
  }

  function fmtDeg(value, digits) {
    if (typeof value !== 'number' || !isFinite(value)) return '—';
    return fr(value, digits === undefined ? 1 : digits) + '°';
  }

  function fmtRa(deg) {
    if (typeof deg !== 'number' || !isFinite(deg)) return '—';
    var hours = ((deg % 360) + 360) % 360 / 15;
    var h = Math.floor(hours);
    var m = (hours - h) * 60;
    if (m >= 59.95) { m = 0; h = (h + 1) % 24; }
    return h + 'h ' + (m < 10 ? '0' : '') + fr(m, 1) + 'm';
  }

  function fmtDec(deg) {
    if (typeof deg !== 'number' || !isFinite(deg)) return '—';
    var sign = deg < 0 ? '\u2212' : '+';
    var abs = Math.abs(deg);
    var d = Math.floor(abs);
    var m = (abs - d) * 60;
    if (m >= 59.95) { m = 0; d += 1; }
    return sign + d + '° ' + (m < 10 ? '0' : '') + fr(m, 1) + '\u2032';
  }

  function fmtDuration(minutes) {
    if (typeof minutes !== 'number' || !isFinite(minutes) || minutes <= 0) return '—';
    var total = Math.round(minutes);
    var h = Math.floor(total / 60);
    var m = total % 60;
    if (h === 0) return m + ' min';
    return h + ' h ' + (m < 10 ? '0' + m : m);
  }

  function fmtSeconds(value) {
    if (typeof value !== 'number' || !isFinite(value) || value <= 0) return '—';
    var total = Math.round(value);
    var m = Math.floor(total / 60);
    var r = total % 60;
    if (!m) return r + ' s';
    return m + ' min' + (r ? ' ' + r + ' s' : '');
  }

  // Taille sur le ciel en arcmin → « 3,0° », « 42′ » ou « ponctuel ».
  function fmtSize(arcmin) {
    if (typeof arcmin !== 'number' || !isFinite(arcmin) || arcmin <= 0) return 'ponctuel';
    var deg = arcmin / 60;
    if (deg < 0.01) return fr(arcmin * 60, 0) + '\u2033';
    if (deg < 1) return fr(arcmin, 0) + '\u2032';
    return fr(deg, 1) + '\u00b0';
  }

  function fmtBytes(bytes) {
    if (typeof bytes !== 'number' || !isFinite(bytes)) return '';
    if (bytes >= 1073741824) return fr(bytes / 1073741824, 1) + ' Go';
    return fr(bytes / 1048576, 1) + ' Mo';
  }

  function parseDate(iso) {
    var d = iso ? new Date(iso) : new Date();
    return isNaN(d.getTime()) ? new Date() : d;
  }

  function fmtLocalTime(iso) {
    try {
      return parseDate(iso).toLocaleTimeString('fr-FR', { hour12: false });
    } catch (e) {
      return '—';
    }
  }

  function fmtUtcTime(iso) {
    return parseDate(iso).toISOString().slice(11, 19);
  }

  /* ---------- Horloge locale (sans requête réseau) ---------- */

  function paintClock(ms) {
    var iso = new Date(ms).toISOString();
    setText('clockUtc', fmtUtcTime(iso));
    setText('clockLocal', fmtLocalTime(iso));
    setText('siteTimeValue', fmtLocalTime(iso));
    setText('footerClock', fmtLocalTime(iso) + ' · ' +
      (siteValid ? 'site défini' : 'site non défini'));
  }

  function syncClock(iso) {
    clockBaseMs = parseDate(iso).getTime();
    clockBaseAt = Date.now();
    paintClock(clockBaseMs);
  }

  function tickClock() {
    if (clockBaseMs === null) return;
    paintClock(clockBaseMs + (Date.now() - clockBaseAt));
  }

  /* ---------- Accès API ---------- */

  function apiError(code, message) {
    var err = new Error(message);
    err.code = code;
    return err;
  }

  function api(path, body) {
    var opts = { headers: { Accept: 'application/json' }, cache: 'no-store' };
    if (body !== undefined) {
      opts.method = 'POST';
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    // Un CM4 muet ne doit pas figer l'interface : la requête est abandonnée au
    // bout de REQUEST_TIMEOUT_MS et la boucle repart au cycle suivant.
    var controller = null;
    if (typeof AbortController === 'function') {
      controller = new AbortController();
      opts.signal = controller.signal;
    }
    var timer = setTimeout(function () {
      if (controller) controller.abort();
    }, REQUEST_TIMEOUT_MS);

    return fetch(path, opts).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        if (text) {
          try { data = JSON.parse(text); } catch (e) { data = null; }
        }
        if (!res.ok || (data && data.ok === false)) {
          var info = (data && data.error) || {};
          throw apiError(info.code || 'HTTP_' + res.status,
            info.message || 'Erreur ' + res.status + ' du calculateur CM4.');
        }
        return data || {};
      });
    }).then(function (value) {
      // succès : on relâche le délai
      clearTimeout(timer);
      return value;
    }, function (err) {
      // L'abandon peut survenir pendant la lecture du corps aussi bien
      // qu'attaché à `fetch` : le traitement des erreurs est donc commun aux
      // deux phases (sinon un DOMException brut remontait à l'interface).
      clearTimeout(timer);
      if (err && typeof err.code === 'string') throw err;
      if (err && (err.name === 'AbortError' || err.code === 20)) {
        throw apiError('TIMEOUT', 'Le calculateur CM4 ne répond pas (délai dépassé).');
      }
      throw apiError('NETWORK', 'CM4 injoignable — vérifiez le Wi-Fi local et que le calculateur est allumé.');
    });
  }

  function showMessage(text, tone, timeout) {
    var el = $('msgArea');
    if (!el) return;
    setText(el, text);
    el.className = 'message' + (tone ? ' ' + tone : '');
    el.removeAttribute('hidden');
    if (msgTimer) { clearTimeout(msgTimer); msgTimer = null; }
    msgTimer = setTimeout(function () {
      el.setAttribute('hidden', '');
    }, timeout || MSG_TIMEOUT_MS);
  }

  function fail(err) {
    showMessage((err && err.message) || 'Erreur inconnue.', 'error', 15000);
  }

  function clearNetworkMessage() {
    // Seul le message émis par la boucle de rafraîchissement est effacé (un
    // message d'action, lui, garde son propre délai et son texte).
    if (!networkDown) return;
    networkDown = false;
    var el = $('msgArea');
    if (el) el.setAttribute('hidden', '');
    if (msgTimer) { clearTimeout(msgTimer); msgTimer = null; }
  }

  /* ---------- Rendu de l’état ---------- */

  function isBusy(s) {
    if (!s) return false;
    var st = (s.system && s.system.state) || '';
    if (st === 'GOTO' || st === 'HOMING' || st === 'ALIGN' || st === 'SETTLING') return true;
    if (s.mount && (s.mount.busy ||
        (s.mount.ad && s.mount.ad.moving) ||
        (s.mount.dec && s.mount.dec.moving))) return true;
    return false;
  }

  function renderHeader(sys) {
    sys = sys || {};
    var st = sys.state || 'BOOT';
    var badge = $('stateBadge');
    if (badge) {
      setText(badge, STATE_LABELS[st] || st);
      badge.setAttribute('data-state', st);
    }
    setText('stateMessage', sys.message || (st === 'BOOT' ? 'En attente du calculateur CM4.' : ''));

    var site = sys.site || {};
    siteValid = !!site.valid;
    syncClock(sys.utc);
    setText('siteInfo', site.valid ? fmtDeg(site.lat, 2) + ' ' + fmtDeg(site.lon, 2) : 'non défini');
    mark($('siteInfo'), !!site.valid);

    var link = sys.link || {};
    var motor = link.motor || 'unknown';
    setText('linkInfo', motor === 'ok' ? 'ok' : (motor === 'lost' ? 'perdue' : 'inconnue'));
    mark($('linkInfo'), motor === 'ok');

    setHidden('bannerLink', motor === 'ok');
    if (motor !== 'ok') {
      setText('bannerLink', motor === 'lost'
        ? 'Liaison moteur perdue — mouvements interrompus. Vérifiez le câble UART entre le CM4 et l’ESP32 moteur.'
        : 'Liaison moteur non établie — le pointage est indisponible.');
    }

    var sun = sys.sun || {};
    setText('sunInfo', 'Soleil ' + fmtDeg(sun.alt));
    mark($('sunInfo'), typeof sun.alt === 'number' && sun.alt < -6);

    var storage = sys.storage || {};
    setText('sessionStorage', storage.ok === false
      ? 'indisponible'
      : (typeof storage.free_gb === 'number' ? fr(storage.free_gb, 1) + ' Go libres' : '—'));
  }

  function renderTarget(target) {
    setHidden('objEmpty', !!target);
    setHidden('objCard', !target);
    if (!target) return;

    setText('objId', target.id || '—');
    setText('objName', target.name || target.id || '—');
    setText('objType', TYPE_LABELS[target.type] || target.type || '—');
    setText('objMag', typeof target.magnitude === 'number'
      ? 'mag ' + fr(target.magnitude, 1) : 'mag —');
    setText('objRa', fmtRa(target.ra));
    setText('objDec', fmtDec(target.dec));
    var wide = typeof target.width_arcmin === 'number' ? target.width_arcmin : 0;
    var tall = typeof target.height_arcmin === 'number' ? target.height_arcmin : 0;
    setText('objSize', wide > 0 || tall > 0
      ? fmtSize(wide) + ' \u00d7 ' + fmtSize(tall)
      : 'ponctuel');
    setText('objAlt', fmtDeg(target.alt));
    setText('objAz', fmtDeg(target.az));
    setText('objHorizon', fmtDuration(target.minutes_to_horizon));

    var visible = target.visible !== false;
    var avail = $('objVisible');
    setText(avail, visible ? 'Disponible au pointage' : 'Indisponible');
    if (avail) avail.className = 'avail ' + (visible ? 'ok' : 'bad');

    var reason = target.reason;
    if (!reason && target.goto_allowed === false) {
      reason = visible ? 'Pointage non autorisé pour le moment.' : 'Objet sous l’horizon.';
    }
    setText('objReason', reason || '');
    setHidden('objReason', !reason);

    var plan = target.plan;
    var info = $('planInfo');
    if (plan && plan.patches) {
      var text = 'Zone : ' + plan.cols + ' \u00d7 ' + plan.rows + ' = ' +
        plan.patches + ' champ' + (plan.patches > 1 ? 's' : '') + ' \u00b7 ' +
        fmtSeconds(plan.seconds_per_patch) + ' par champ \u00b7 ' +
        fmtBytes(plan.bytes) + '.';
      if (plan.storage_ok === false) {
        text += ' Volume trop grand pour le disque : ' +
          fmtBytes(plan.free_bytes) + ' libres.';
      }
      setText('planInfo', text);
      if (info) info.className = plan.storage_ok === false ? 'plan bad' : 'plan';
    } else {
      setText('planInfo', 'Zone trop grande pour une seule session.');
      if (info) info.className = 'plan';
    }
    setHidden('planInfo', false);
  }

  function renderMount(mount) {
    mount = mount || {};
    var ad = mount.ad || {};
    var dec = mount.dec || {};
    setText('mountStateValue', mount.state || '—');
    setText('mountTrack', mount.tracking
      ? 'actif · ' + fr(mount.tracking_rate_arcsec_s, 2) + ' "/s'
      : 'arrêté');
    mark($('mountTrack'), !!mount.tracking);
    setText('mountAd', fmtDeg(ad.position_deg, 2));
    setText('mountDec', fmtDeg(dec.position_deg, 2));
  }

  function renderPointing(pointing) {
    if (!pointing) {
      setText('pointErr', '—');
      setText('pointSource', '—');
      return;
    }
    setText('pointErr', fmtDeg(pointing.error_arcsec, 1).replace('°', '"'));
    if (pointing.source === 'solve') {
      var age = (typeof pointing.age_s === 'number') ? Math.round(pointing.age_s) + ' s' : '—';
      setText('pointSource', 'mesure caméra · ' + age);
    } else {
      setText('pointSource', pointing.source === 'model' ? 'modèle de monture' : (pointing.source || '—'));
    }
  }

  function frameName(lastFrame) {
    if (!lastFrame) return null;
    if (typeof lastFrame === 'string') return lastFrame;
    return lastFrame.file || null;
  }

  function renderSession(session, sys) {
    session = session || {};
    sys = sys || {};
    var currentTarget = state && state.target ? state.target.id : null;
    setText('sessionTarget', session.target_id || currentTarget || '—');
    setText('sessionExposure', typeof session.exposure_s === 'number'
      ? fr(session.exposure_s, 1) + ' s' : '10 s');
    setText('sessionFrames', session.active ? String(session.frames || 0) : '—');
    var patchTotal = session.patch_total || 1;
    if (patchTotal > 1) {
      var shown = session.patch_index || 0;
      setText('sessionPatch', shown + '/' + patchTotal + ' · ' +
        (session.patch_cols || 1) + ' × ' + (session.patch_rows || 1) + ' champs · ' +
        (session.frames_per_patch || 0) + ' images par champ');
    } else {
      setText('sessionPatch', session.zone ? '1 champ' : 'aucune');
    }
    if (typeof session.minutes_left === 'number' && session.active) {
      var mins = Math.round(session.minutes_left);
      var left = mins >= 60
        ? Math.floor(mins / 60) + ' h ' + (mins % 60) + ' min'
        : mins + ' min';
      setText('sessionDeadline', 'Fin prévue dans ' + left +
        (session.deadline_reason ? ' (' + session.deadline_reason + ')' : '') + '.');
    } else if (session.end_reason) {
      setText('sessionDeadline', 'Dernière session : ' + session.end_reason + '.');
    } else {
      setText('sessionDeadline', 'Fin prévue : —');
    }

    var name = frameName(session.last_frame);
    setText('sessionLastFrame', 'Dernière image : ' + (name || '—'));

    setHidden('sessionPaused', !session.paused);
    setHidden('bannerSession', !session.paused);
    if (session.paused) {
      var why = session.pause_reason || 'pointage hors limites';
      setText('sessionPaused', 'Acquisition suspendue — ' + why + '. Le système tente de recentrer la cible.');
      setText('bannerSession', 'Acquisition suspendue — ' + why);
    }

    if (sys.storage && sys.storage.ok === false) {
      setText('sessionPaused', 'Stockage indisponible — vérifiez le SSD USB.');
      setHidden('sessionPaused', false);
    }
  }

  function renderAlign(align, sys) {
    align = align || {};
    sys = sys || {};
    if (align.active) {
      setText('alignProgress', 'Étape ' + Math.max(align.step || 1, 1) + ' sur ' + (align.stars_total || 1) + '.');
      var star = align.star;
      setHidden('alignStar', false);
      setText('alignStar', star ? (star.name ? star.name + ' · ' + star.id : star.id) : 'Étoile en cours');
      setText('alignStatus', 'Pointez puis centrez l’étoile, puis validez : le CM4 mesure le champ et corrige le modèle.');
      return;
    }
    setHidden('alignStar', true);
    var known = sys.alignment || {};
    if (sys.aligned) {
      setText('alignProgress', 'Alignement actif sur ' + (known.stars || 0) + ' étoile(s).');
      setText('alignStatus', 'Résidu : ' + fmtDeg(known.rms_arcsec, 1).replace('°', '"') + '. Un nouvel alignement remplace le précédent.');
    } else {
      setText('alignProgress', 'Alignement non démarré.');
      setText('alignStatus', 'Le référencement doit être terminé avant l’alignement.');
    }
  }

  function renderSite(sys) {
    var site = sys.site || {};
    setText('siteLatValue', site.valid ? fmtDeg(site.lat, 3) : '—');
    setText('siteLonValue', site.valid ? fmtDeg(site.lon, 3) : '—');
    setText('siteValidValue', site.valid ? 'défini' : 'manquant');
    setText('siteTimeValue', fmtLocalTime(sys.utc));
    var source = site.source;
    setText('siteSourceValue', 'Source : ' + (source === 'phone' ? 'téléphone'
      : source === 'config' ? 'configuration'
      : source === 'default' ? 'valeur par défaut'
      : source || 'inconnue'));
  }

  function renderEstop(sys) {
    var engaged = sys.state === 'ESTOP';
    document.body.classList.toggle('estop', engaged);
    setText('estopStatus', engaged
      ? 'SÉCURITÉ : ARRÊT D’URGENCE ENGAGÉ — mouvements bloqués'
      : 'Sécurité : arrêt d’urgence au repos');
    var btn = $('btnEstop');
    if (btn && btn.getAttribute('data-armed') !== '1') {
      setText(btn, engaged ? 'Arrêt engagé' : 'Arrêt d’urgence');
    }
  }

  function renderDiagnostics(sys, full) {
    sys = sys || {};
    var errors = sys.errors || [];
    var key = errors.map(function (e) { return (e.code || '') + '|' + (e.message || ''); }).join(';');
    if (key !== lastErrorsKey) {
      lastErrorsKey = key;
      var list = $('errorsList');
      if (list) {
        list.textContent = '';
        if (!errors.length) {
          var li = document.createElement('li');
          li.className = 'empty';
          li.textContent = 'Aucune erreur signalée.';
          list.appendChild(li);
        } else {
          errors.forEach(function (err) {
            var item = document.createElement('li');
            var code = document.createElement('span');
            code.className = 'error-code';
            code.textContent = err.code || 'ERREUR';
            item.appendChild(code);
            item.appendChild(document.createTextNode(err.message || ''));
            list.appendChild(item);
          });
        }
      }
    }

    var version = sys.version || {};
    setText('versionValue', version.cm4
      ? version.cm4 + ' · protocole ' + (version.protocol === undefined ? '—' : version.protocol)
      : '—');
    setText('motorFwValue', version.motor_fw || '—');

    var solve = (full && full.platesolve) || {};
    var last = solve.last;
    setText('solverValue', solve.solver
      ? solve.solver + (last && typeof last.duration_s === 'number'
        ? ' · ' + fr(last.duration_s, 1) + ' s' : '')
      : '—');
  }

  function updateButtons() {
    if (!state) return;
    var sys = state.system || {};
    var busy = isBusy(state);
    var engaged = sys.state === 'ESTOP';
    var target = state.target;
    var session = state.session || {};
    var align = state.align || {};

    setDisabled('btnGoto', !target || target.goto_allowed === false || busy || engaged);
    setDisabled('btnAbort', !(busy || (state.mount && state.mount.tracking) || session.active));
    setDisabled('btnHoming', busy || engaged);
    setDisabled('btnSessionStart', !!session.active || !target || engaged);
    setDisabled('btnSessionStop', !session.active);
    setDisabled('btnAlignStart', !!align.active || busy || engaged);
    setDisabled('btnAlignPoint', !align.active || engaged);
    setDisabled('btnAlignCancel', !align.active);
    var estimate = $('btnEstop');
    if (estimate) setDisabled('btnEstop', engaged);
    setDisabled('btnEstopClear', !engaged);
  }

  function render(next) {
    if (!next || typeof next !== 'object') return;
    state = next;
    var sys = next.system || {};
    if (next.target && next.target.id) selectedId = next.target.id;

    renderHeader(sys);
    renderTarget(next.target || null);
    renderMount(next.mount || {});
    renderPointing(next.pointing || null);
    renderSession(next.session || {}, sys);
    renderAlign(next.align || {}, sys);
    renderSite(sys);
    renderDiagnostics(sys, next);
    renderEstop(sys);
    updateButtons();
    markSelection();
  }

  function markSelection() {
    var list = $('resultsList');
    if (!list) return;
    var nodes = list.querySelectorAll('button[data-id]');
    for (var i = 0; i < nodes.length; i += 1) {
      nodes[i].setAttribute('aria-current',
        nodes[i].getAttribute('data-id') === selectedId ? 'true' : 'false');
    }
  }

  /* ---------- Catalogue ---------- */

  function renderResults(objects, count) {
    var key = objects.map(function (o) { return o.id; }).join(',');
    setText('resultsCount', objects.length
      ? (typeof count === 'number' && count > objects.length
        ? objects.length + ' sur ' + count + ' objets'
        : objects.length + (objects.length > 1 ? ' objets' : ' objet'))
      : 'Aucun objet trouvé.');

    if (key === lastResultsKey) {
      markSelection();
      return;
    }
    lastResultsKey = key;

    var list = $('resultsList');
    if (!list) return;
    list.textContent = '';
    var frag = document.createDocumentFragment();

    objects.forEach(function (obj) {
      var li = document.createElement('li');
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'result';
      button.setAttribute('data-id', obj.id);
      button.setAttribute('aria-current', obj.id === selectedId ? 'true' : 'false');

      var id = document.createElement('span');
      id.className = 'result-id';
      id.textContent = obj.id;

      var name = document.createElement('span');
      name.className = 'result-name';
      name.textContent = obj.name || obj.id;

      var meta = document.createElement('span');
      meta.className = 'result-meta';
      var parts = [TYPE_LABELS[obj.type] || obj.type || 'Objet'];
      if (typeof obj.magnitude === 'number') parts.push('mag ' + fr(obj.magnitude, 1));
      if (typeof obj.width_arcmin === 'number' && obj.width_arcmin > 0) {
        var wide = obj.width_arcmin;
        var tall = typeof obj.height_arcmin === 'number' ? obj.height_arcmin : wide;
        parts.push(fmtSize(wide) + ' × ' + fmtSize(tall));
      }
      meta.textContent = parts.join(' · ');

      button.appendChild(id);
      button.appendChild(name);
      button.appendChild(meta);
      li.appendChild(button);
      frag.appendChild(li);
    });

    list.appendChild(frag);
  }

  function loadCategories() {
    return api('/api/catalog/categories').then(function (data) {
      var categories = data.categories || [];
      var select = $('categorySelect');
      if (!select) return;
      var current = select.value;
      select.textContent = '';
      var all = document.createElement('option');
      all.value = '';
      all.textContent = 'Toutes les catégories';
      select.appendChild(all);
      categories.forEach(function (cat) {
        var option = document.createElement('option');
        option.value = cat.id;
        option.textContent = cat.label + (typeof cat.count === 'number' ? ' (' + cat.count + ')' : '');
        select.appendChild(option);
      });
      select.value = current;
    }, function () {
      setText('resultsCount', 'Catégories indisponibles (CM4 injoignable).');
    });
  }

  function runSearch() {
    var query = $('searchInput') ? $('searchInput').value.trim() : '';
    var category = $('categorySelect') ? $('categorySelect').value : '';
    var url = '/api/catalog?q=' + encodeURIComponent(query) +
      '&category=' + encodeURIComponent(category) + '&limit=50';
    setText('resultsCount', 'Recherche…');
    return api(url).then(function (data) {
      renderResults(data.objects || [], data.count);
    }, function (err) {
      setText('resultsCount', 'Recherche impossible.');
      fail(err);
    });
  }

  function scheduleSearch() {
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(runSearch, SEARCH_DEBOUNCE_MS);
  }

  function selectObject(id) {
    if (!id) return;
    selectedId = id;
    markSelection();
    return api('/api/target', { id: id }).then(function (data) {
      if (data.target) renderTarget(data.target);
      updateButtons();
      refresh();
    }, function (err) {
      fail(err);
    });
  }

  /* ---------- Images ---------- */

  function loadFrames() {
    return api('/api/images?limit=10').then(function (data) {
      var frames = data.frames || [];
      var key = frames.map(function (f) { return f.file; }).join(',');
      if (key === lastFramesKey) return;
      lastFramesKey = key;
      var list = $('framesList');
      if (!list) return;
      list.textContent = '';
      if (!frames.length) {
        var empty = document.createElement('li');
        empty.className = 'empty';
        empty.textContent = 'Aucune image enregistrée.';
        list.appendChild(empty);
        return;
      }
      frames.forEach(function (frame) {
        var li = document.createElement('li');
        var name = document.createElement('span');
        name.className = 'frame-name';
        name.textContent = frame.file;
        var time = document.createElement('span');
        time.className = 'frame-time';
        time.textContent = fmtLocalTime(frame.at) + ' · ' + fmtBytes(frame.bytes);
        li.appendChild(name);
        li.appendChild(time);
        list.appendChild(li);
      });
    }, function () {
      /* le bandeau global signale déjà la perte de liaison */
    });
  }

  /* ---------- Actions ---------- */

  function post(path, body, okText) {
    return api(path, body).then(function (data) {
      if (okText) showMessage(okText, 'ok');
      refresh();
      if (path === '/api/session' || path === '/api/align') loadFrames();
      return data;
    }, function (err) {
      fail(err);
      return null;
    });
  }

  function confirmed(button, normalLabel, armedLabel, action) {
    if (!button) return;
    if (button.getAttribute('data-armed') === '1') {
      var timer = button.getAttribute('data-timer');
      if (timer) clearTimeout(Number(timer));
      button.setAttribute('data-armed', '0');
      button.removeAttribute('data-timer');
      button.classList.remove('armed');
      setText(button, normalLabel);
      action();
      return;
    }
    button.setAttribute('data-armed', '1');
    button.classList.add('armed');
    setText(button, armedLabel);
    var handle = setTimeout(function () {
      button.setAttribute('data-armed', '0');
      button.removeAttribute('data-timer');
      button.classList.remove('armed');
      setText(button, normalLabel);
    }, 4000);
    button.setAttribute('data-timer', String(handle));
  }

  function usePhoneSite() {
    var hint = $('siteHint');
    if (!navigator.geolocation) {
      if (hint) hint.textContent = 'La géolocalisation n’est pas disponible dans ce navigateur. Saisissez le site côté CM4.';
      showMessage('Géolocalisation indisponible sur cet appareil.', 'error');
      return;
    }
    setDisabled('btnUseSite', true);
    if (hint) hint.textContent = 'Localisation en cours…';
    navigator.geolocation.getCurrentPosition(function (position) {
      var coords = position.coords;
      var payload = {
        lat: coords.latitude,
        lon: coords.longitude,
        height_m: typeof coords.altitude === 'number' ? coords.altitude : 0,
        utc: new Date().toISOString(),
        tz_offset_min: -new Date().getTimezoneOffset()
      };
      api('/api/site', payload).then(function (data) {
        if (hint) {
          hint.textContent = 'Position enregistrée : ' + fmtDeg(coords.latitude, 3) + ', ' +
            fmtDeg(coords.longitude, 3) + ' (précision ' + fmtDeg(coords.accuracy, 0) + ').';
        }
        showMessage('Position et heure du téléphone transmises au CM4.', 'ok');
        if (data.system) renderHeader(data.system);
        refresh();
      }, function (err) {
        if (hint) hint.textContent = 'Refus du CM4 : ' + err.message;
        fail(err);
      }).then(function () {
        setDisabled('btnUseSite', false);
      });
    }, function (error) {
      var message = 'Localisation impossible.';
      if (error.code === 1) message = 'Géolocalisation refusée par le navigateur.';
      else if (error.code === 2) message = 'Position indisponible (GPS du téléphone).';
      else if (error.code === 3) message = 'Délai de localisation dépassé.';
      if (!window.isSecureContext) message += ' La géolocalisation exige HTTPS ou localhost.';
      if (hint) hint.textContent = message;
      showMessage(message, 'error');
      setDisabled('btnUseSite', false);
    }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
  }

  function wireEvents() {
    var search = $('searchInput');
    if (search) {
      search.addEventListener('input', scheduleSearch);
      search.addEventListener('search', scheduleSearch);
      search.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') {
          if (searchTimer) clearTimeout(searchTimer);
          runSearch();
        }
      });
    }
    var category = $('categorySelect');
    if (category) category.addEventListener('change', function () {
      if (searchTimer) clearTimeout(searchTimer);
      runSearch();
    });

    var results = $('resultsList');
    if (results) results.addEventListener('click', function (event) {
      var button = event.target.closest ? event.target.closest('button[data-id]') : null;
      if (button) selectObject(button.getAttribute('data-id'));
    });

    var goto = $('btnGoto');
    if (goto) goto.addEventListener('click', function () {
      var target = state && state.target;
      if (!target) { showMessage('Aucun objet sélectionné.', 'error'); return; }
      post('/api/goto', { id: target.id }, 'Pointage lancé vers ' + target.id + '.');
    });

    var abort = $('btnAbort');
    if (abort) abort.addEventListener('click', function () {
      post('/api/abort', {}, 'Mouvements arrêtés.');
    });

    var homing = $('btnHoming');
    if (homing) homing.addEventListener('click', function () {
      post('/api/homing', {}, 'Référencement des deux axes lancé.');
    });

    var sessionStart = $('btnSessionStart');
    if (sessionStart) sessionStart.addEventListener('click', function () {
      var target = state && state.target;
      if (!target) { showMessage('Sélectionnez une cible avant de démarrer l’acquisition.', 'error'); return; }
      post('/api/session', { action: 'start', id: target.id, exposure_s: 10 },
        'Acquisition démarrée sur ' + target.id + '.');
    });

    var sessionStop = $('btnSessionStop');
    if (sessionStop) sessionStop.addEventListener('click', function () {
      post('/api/session', { action: 'stop' }, 'Acquisition arrêtée.');
    });

    var alignStart = $('btnAlignStart');
    if (alignStart) alignStart.addEventListener('click', function () {
      var select = $('alignStars');
      var stars = select ? parseInt(select.value, 10) || 1 : 1;
      post('/api/align', { action: 'start', stars: stars },
        'Alignement démarré : ' + stars + ' étoile' + (stars > 1 ? 's' : '') + '.');
    });

    var alignPoint = $('btnAlignPoint');
    if (alignPoint) alignPoint.addEventListener('click', function () {
      var align = state && state.align;
      var star = align && align.star;
      if (!star || !star.id) { showMessage('Aucune étoile d’alignement en cours.', 'error'); return; }
      post('/api/align', { action: 'point', id: star.id }, 'Étoile ' + star.id + ' validée.');
    });

    var alignCancel = $('btnAlignCancel');
    if (alignCancel) alignCancel.addEventListener('click', function () {
      post('/api/align', { action: 'cancel' }, 'Alignement annulé.');
    });

    var site = $('btnUseSite');
    if (site) site.addEventListener('click', usePhoneSite);

    var estop = $('btnEstop');
    if (estop) estop.addEventListener('click', function () {
      confirmed(estop, 'Arrêt d’urgence', 'Confirmer ?', function () {
        post('/api/safety/estop', { action: 'engage' }, 'Arrêt d’urgence engagé.');
      });
    });

    var estopClear = $('btnEstopClear');
    if (estopClear) estopClear.addEventListener('click', function () {
      confirmed(estopClear, 'Relâcher', 'Confirmer ?', function () {
        post('/api/safety/estop', { action: 'clear' }, 'Arrêt d’urgence relâché.');
      });
    });
  }

  /* ---------- Boucle d’état ---------- */

  function refresh() {
    if (polling) return Promise.resolve();
    polling = true;
    return api('/api/state').then(function (next) {
      polling = false;
      clearNetworkMessage();
      render(next);
      pollCount += 1;
      if (pollCount % IMAGE_EVERY_N_POLLS === 0 && next.session && next.session.active) loadFrames();
    }, function (err) {
      polling = false;
      setText('linkInfo', 'hors ligne');
      mark($('linkInfo'), false);
      networkDown = true;
      showMessage(err.message, 'error', 30000);
    });
  }

  function delayFor(s) {
    var st = (s && s.system && s.system.state) || '';
    if (st === 'GOTO' || st === 'HOMING' || st === 'ALIGN' || st === 'SETTLING') {
      return POLL_BUSY_MS;
    }
    return POLL_IDLE_MS;
  }

  function schedulePoll(delay) {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(pollTick, delay);
  }

  function pollTick() {
    pollTimer = null;
    refresh().then(function () {
      // La boucle ne s'arrête jamais : onglet masqué, elle ralentit seulement.
      // L'arrêter figeait l'affichage quand le navigateur considère l'onglet
      // caché en permanence (panneau d'aperçu intégré, fenêtre minimisée).
      var delay = delayFor(state);
      if (document.hidden) delay = Math.max(delay, POLL_HIDDEN_MS);
      schedulePoll(delay);
    });
  }

  function init() {
    wireEvents();
    loadCategories();
    runSearch();
    loadFrames();
    refresh();
    schedulePoll(POLL_IDLE_MS);
    setInterval(tickClock, 1000);
    // Une seule politique de rafraîchissement : la boucle ne s'arrête jamais,
    // elle ralentit à POLL_HIDDEN_MS quand l'onglet est masqué (`pollTick`).
    // Au retour au premier plan, on rafraîchit sans attendre.
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) {
        tickClock();
        schedulePoll(0);
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.__telescopeUI = {
    render: render,
    refresh: refresh,
    api: api,
    getState: function () { return state; }
  };
}());
