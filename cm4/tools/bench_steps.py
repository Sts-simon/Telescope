"""Campagne de mesure : durée de chaque étape du logiciel.

Mesure sur le PC de développement, puis estime le temps sur CM4 avec un
facteur multiplicateur (`--factor`, 8 par défaut). Les temps matériels —
pose, mouvement, stabilisation — ne sont pas multipliés : ils ne dépendent
pas du processeur.

Usage : depuis `cm4/`, `python3 tools/bench_steps.py [--factor 8]`.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CM4_DIR = Path(__file__).resolve().parents[1]
if str(CM4_DIR) not in sys.path:
    sys.path.insert(0, str(CM4_DIR))

from telescope.camera import pack_raw10, write_raw_frame  # noqa: E402
from telescope.config import Config
from telescope.service import TelescopeService
from telescope import web

ROOT = Path(tempfile.mkdtemp(prefix="bench-steps-"))
CANDIDATES = ("M042", "M045", "NGC2264", "NGC869", "M031", "Vega")


def bench(fn, repeat: int = 5) -> float:
    """Médiane en millisecondes."""
    fn()
    times = []
    for _ in range(repeat):
        started = time.perf_counter()
        fn()
        times.append((time.perf_counter() - started) * 1000.0)
    return statistics.median(times)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factor", type=float, default=8.0,
                        help="facteur CM4 / PC (défaut 8)")
    args = parser.parse_args()
    factor = args.factor

    config = Config()
    config.camera.exposure_s = 0.5
    config.camera.solve_exposure_s = 1.0
    config.storage.root = str(ROOT)
    config.mount.settle_time_s = 0.05
    for axis in (config.mount.ad, config.mount.dec):
        axis.max_rate_steps_s = 40000
        axis.accel_steps_s2 = 60000
    config.site.lat = 45.0
    config.site.lon = 5.0
    config.site.height_m = 300.0
    config.site.valid = True
    config.site.source = "config"

    svc = TelescopeService(config, sim=True, storage_root=ROOT)
    deadline = time.monotonic() + 5
    while svc.motor.status is None and time.monotonic() < deadline:
        time.sleep(0.05)
    svc.home()
    deadline = time.monotonic() + 60
    while svc.state_name != "IDLE" and time.monotonic() < deadline:
        time.sleep(0.1)

    now = svc.now()
    entry = svc.catalog.get("M031")
    wide = svc.catalog.get("NGC6960") or entry
    frame = svc._capture(config.camera.solve_exposure_s)
    svc.selected = entry

    rows: list[tuple[str, float, str]] = []

    def add(name: str, ms: float, note: str, hardware: bool = False) -> None:
        rows.append((name, ms, note, hardware))

    startup = bench(
        lambda: subprocess.run(
            [sys.executable, "-c", "import telescope.web, telescope.service"],
            cwd=str(CM4_DIR),
            env={**os.environ, "PYTHONPATH": "."},
            capture_output=True,
            check=True,
        ),
        repeat=3,
    )
    add("Démarrage : import du logiciel", startup, "au boot du CM4")

    add(
        "Plan d'un objet (M31)",
        bench(lambda: svc._plan_preview(
            entry, svc.catalog.coord(entry, svc.now(), svc.observer), svc.now())),
        "champs, poses, volume",
    )
    add(
        "Plan d'un objet (NGC6960)",
        bench(lambda: svc._plan_preview(
            wide, svc.catalog.coord(wide, svc.now(), svc.observer), svc.now())),
        "objet large, plus de champs",
    )
    add(
        "Grille de champs (M31)",
        bench(lambda: svc._zone_patches(
            svc._target_zone(entry, svc.now(),
                             svc.catalog.coord(entry, svc.now(), svc.observer)))),
        "zone -> grille",
    )
    add(
        "Capture simulée (rendu du champ)",
        bench(lambda: svc._capture(config.camera.solve_exposure_s)),
"simulation seulement : pas le capteur",
    )
    add(
        "Empaquetage RAW 10 bits",
        bench(lambda: pack_raw10(frame.data)),
        f"{svc._frame_bytes() / 1e6:.1f} Mo en mémoire",
    )
    add(
        "Écriture image + métadonnée",
        bench(lambda: write_raw_frame(frame, ROOT / "bench", "M031", 1)),
        "disque du PC",
    )
    add(
        "Plate solving simulé",
        bench(lambda: svc.solver.solve(frame)),
        "ASTAP sur le CM4",
    )
    add(
        "Mesure + recadrage (image déjà prise)",
        bench(lambda: svc._measure_and_correct(frame, session=True)),
        "solve + calcul d'écart",
    )
    add(
        "État complet (JSON pour l'écran)",
        bench(lambda: svc.state()),
        "rafraîchi par l'interface",
    )

    server = web.serve(svc, "127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(path: str) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        connection.close()

    add("API GET /api/state", bench(lambda: get("/api/state")), "boucle locale")
    add("API GET /api/catalog?q=m", bench(lambda: get("/api/catalog?q=m")),
        "recherche dans 348 objets")
    add("API GET /app.js", bench(lambda: get("/app.js")), "page de l'interface")

    parts = {"move": 0.0, "settle": 0.0, "solve": 0.0, "solves": 0}
    original_move = svc._execute_move
    original_settle = svc._settle
    original_solve = svc._solve_at_current_pointing

    def timed_move(target):
        started = time.perf_counter()
        original_move(target)
        parts["move"] += time.perf_counter() - started

    def timed_settle():
        started = time.perf_counter()
        original_settle()
        parts["settle"] += time.perf_counter() - started

    def timed_solve():
        started = time.perf_counter()
        result = original_solve()
        parts["solve"] += time.perf_counter() - started
        parts["solves"] += 1
        return result

    svc._execute_move = timed_move
    svc._settle = timed_settle
    svc._solve_at_current_pointing = timed_solve
    started = time.perf_counter()
    svc._goto_task(entry)
    goto_s = time.perf_counter() - started
    svc._execute_move = original_move
    svc._settle = original_settle
    svc._solve_at_current_pointing = original_solve

    add("Pointage : mouvement (matériel)", parts["move"] * 1000.0,
        "slews simulés au temps réel", hardware=True)
    add("Pointage : stabilisation (matériel)", parts["settle"] * 1000.0,
        "settle_time_s", hardware=True)
    add(f"Pointage : {parts['solves']} mesures de contrôle",
        parts["solve"] * 1000.0, "capture + solve après chaque essai")
    rest = goto_s - parts["move"] - parts["settle"] - parts["solve"]
    add("Pointage : reste (calculs, liaisons)", rest * 1000.0, "modèle, butées, états")
    add("Pointage complet (simulé)", goto_s * 1000.0,
        "la somme des lignes ci-dessus", hardware=True)

    # -- boucle d'acquisition réelle en simulation ----------------------
    chosen = None
    from telescope import safety  # noqa: PLC0415 - chemin de mesure

    for candidate in CANDIDATES:
        item = svc.catalog.get(candidate)
        if item is None:
            continue
        coord = svc.catalog.coord(item, svc.now(), svc.observer)
        if safety.check_target(coord, svc.now(), svc.observer, config.safety).allowed:
            chosen = item
            break
    session_note = "aucune cible levée sous l'horizon"
    intervals: list[float] = []
    if chosen is not None:
        svc.session_action("start", chosen.id, 0.5)
        marks: list[float] = []
        end = time.monotonic() + 40
        while len(marks) < 25 and time.monotonic() < end:
            frames = svc.session.frames
            if frames > len(marks):
                marks.extend([time.monotonic()] * (frames - len(marks)))
            time.sleep(0.005)
        svc.session_action("stop")
        if len(marks) > 3:
            gaps = [b - a for a, b in zip(marks, marks[1:]) if b > a]
            intervals = sorted(gaps)[: max(1, len(gaps) * 3 // 4)]
        session_note = f"{chosen.id} : {len(marks)} images en pose de 0,5 s"

    # -- tableau --------------------------------------------------------
    print()
    print(f"PC : AMD Ryzen 7 5700G, 16 fils. Facteur CM4 = x{factor:g}.")
    print()
    header = f"{'Étape':42} {'PC (ms)':>9} {'CM4 (ms)':>10}  Remarque"
    print(header)
    print("-" * len(header))
    total_cpu = 0.0
    for name, ms, note, hardware in rows:
        estimate = ms if hardware else ms * factor
        if not hardware:
            total_cpu += estimate
        print(f"{name:42} {ms:9.1f} {estimate:10.1f}  {note}")
    print(f"{'Somme indicative de ces étapes':42} {'':9} {total_cpu:10.1f}")

    if intervals:
        per_image = statistics.median(intervals)
        print()
        print(f"Boucle d'acquisition ({session_note})")
        print("  La caméra simulée ne fait pas attendre la pose : l'intervalle")
        print("  mesuré est le coût processeur d'une image.")
        print(f"  coût processeur par image (PC)   : {per_image * 1000:8.1f} ms")
        print(f"  coût processeur par image (CM4)  : {per_image * 1000 * factor:8.1f} ms")
        print(f"  une image réelle de 10 s (CM4)   : {(10.0 + per_image * factor) * 1000:8.1f} ms")
        print("  une mesure de pointage tous les deux images, au plus toutes")
        print("  les 15 s : le plate solving s'ajoute par-dessus.")
        print()
        print("Le plan de session compte ce coût processeur par image")
        print(f"({per_image * 1000 * factor:.0f} ms, réglable par")
        print("mosaic.frame_processing_s) et 8 s par passage pour le pointage.")
        print("Le vrai plate solving (1 à 5 s) tous les deux images reste à")
        print("mesurer sur le CM4.")

    print()
    print("Temps matériels, non multipliés : pose, mouvement, stabilisation.")
    print("ASTAP n'est pas installé sur ce PC : le plate solving simulé ne")
    print("donne pas son temps. Sur un Pi 4, ASTAP résout en 1 à 5 s selon")
    print("le ciel et la base d'étoiles ; le CM4 est proche d'un Pi 4.")
    print(f"Dossier de mesure : {ROOT}")

    server.shutdown()
    svc.session_action("stop")
    svc.close()
    import shutil  # noqa: PLC0415 - nettoyage

    shutil.rmtree(ROOT, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
