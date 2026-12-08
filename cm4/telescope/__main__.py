"""Point d'entrée du calculateur central.

    python3 -m telescope --sim                  # démonstration, http://127.0.0.1:8080
    python3 -m telescope --hardware             # UART réels, caméra, ASTAP
"""

from __future__ import annotations

import argparse
import signal
import sys
import time

from .config import Config
from .service import TelescopeService
from .web import serve


def _parse_site(value: str) -> tuple[float, float, float]:
    parts = [part.strip() for part in value.split(",")]
    if len(parts) < 2:
        raise argparse.ArgumentTypeError("format attendu : LAT,LON[,ALT]")
    try:
        lat, lon = float(parts[0]), float(parts[1])
        height = float(parts[2]) if len(parts) > 2 else 0.0
    except ValueError as exc:
        raise argparse.ArgumentTypeError("coordonnées non numériques") from exc
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise argparse.ArgumentTypeError("coordonnées hors domaine")
    return lat, lon, height


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="telescope",
        description="Pilotage du télescope GoTo (calculateur CM4).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="adresse d'écoute")
    parser.add_argument("--port", type=int, default=8080, help="port HTTP")
    parser.add_argument(
        "--sim",
        action="store_true",
        help="simulation complète (moteurs, caméra, solveur) — défaut",
    )
    parser.add_argument(
        "--hardware",
        action="store_true",
        help="matériel réel : UART, Picamera2, ASTAP",
    )
    parser.add_argument("--config", default=None, help="fichier JSON de configuration")
    parser.add_argument(
        "--site",
        type=_parse_site,
        default=None,
        help="position de l'observateur LAT,LON[,ALT] (sinon fournie par le téléphone)",
    )
    parser.add_argument("--storage", default=None, help="répertoire des images")
    parser.add_argument("--verbose", action="store_true", help="journal des requêtes")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = Config.load(args.config)
    sim = not args.hardware

    if args.site:
        lat, lon, height = args.site
        config.site.lat = lat
        config.site.lon = lon
        config.site.height_m = height
        config.site.valid = True
        config.site.source = "config"

    if sim:
        # La simulation accélère les déplacements : un pointage réel prend
        # jusqu'à 10 minutes (cahier des charges §4.3), la démonstration non.
        for axis in (config.mount.ad, config.mount.dec):
            axis.max_rate_steps_s = max(axis.max_rate_steps_s, 6000)
            axis.accel_steps_s2 = max(axis.accel_steps_s2, 20000)

    service = TelescopeService(config, sim=sim, storage_root=args.storage)
    server = serve(service, args.host, args.port, verbose=args.verbose)

    print(
        f"Télescope GoTo — mode {'simulation' if sim else 'matériel'}\n"
        f"  interface : http://{args.host}:{args.port}/\n"
        f"  API       : http://{args.host}:{args.port}/api/state\n"
        f"  images    : {service.session.directory}\n"
        f"  site      : {service.observer.lat_deg:.3f}, {service.observer.lon_deg:.3f}"
        f" ({'valide' if service.site_valid else 'à définir depuis le téléphone'})\n"
        f"  catalogue : {len(service.catalog)} objets",
        flush=True,
    )

    def _shutdown(_signum, _frame) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\narrêt…", flush=True)
    finally:
        server.server_close()
        service.close()
        time.sleep(0.1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
