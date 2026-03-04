#!/usr/bin/env python3
"""Realiza múltiples peticiones HTTP y clasifica respuestas por código de estado.

Reglas por defecto:
- 403 => inválido
- 406 => válido
- 200 => válido
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass


DEFAULT_VALIDOS = {200, 406}
DEFAULT_INVALIDOS = {403}


@dataclass
class Resultado:
    intento: int
    url: str
    status: int
    clasificacion: str
    detalle: str = ""


class Clasificador:
    def __init__(self, validos: set[int], invalidos: set[int]) -> None:
        self.validos = validos
        self.invalidos = invalidos

    def clasificar(self, status: int) -> str:
        if status in self.validos:
            return "valido"
        if status in self.invalidos:
            return "invalido"
        return "otro"


def parse_status_codes(raw: str) -> set[int]:
    values = {int(x.strip()) for x in raw.split(",") if x.strip()}
    if not values:
        raise ValueError("Debes indicar al menos un código HTTP.")
    return values


def parse_headers(values: list[str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in values:
        if ":" not in item:
            raise ValueError(f"Header inválido '{item}'. Usa formato 'Nombre: valor'.")
        name, value = item.split(":", 1)
        headers[name.strip()] = value.strip()
    return headers


def extract_status_from_network_error(reason: str) -> int:
    # Algunos proxies devuelven errores tipo: "Tunnel connection failed: 403 Forbidden".
    match = re.search(r"\b(\d{3})\b", reason)
    if match:
        return int(match.group(1))
    return -1


def hacer_peticion(
    url: str,
    method: str,
    timeout: float,
    headers: dict[str, str],
    body: str | None = None,
) -> tuple[int, str]:
    data = body.encode("utf-8") if body is not None else None
    req = urllib.request.Request(url=url, method=method.upper(), data=data)

    req.add_header("User-Agent", "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 Chrome/125.0 Mobile")
    req.add_header("Accept", "text/html,application/json,*/*")

    for name, value in headers.items():
        req.add_header(name, value)

    if data is not None and "Content-Type" not in {k.title(): v for k, v in headers.items()}:
        req.add_header("Content-Type", "application/json")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), "ok"
    except urllib.error.HTTPError as e:
        return int(e.code), str(e.reason)
    except urllib.error.URLError as e:
        reason = str(e.reason)
        possible_http = extract_status_from_network_error(reason)
        if possible_http != -1:
            return possible_http, f"Error de red con código detectado: {reason}"
        return -1, f"Error de red: {reason}"


def ejecutar(
    urls: list[str],
    repeticiones: int,
    method: str,
    timeout: float,
    headers: dict[str, str],
    body: str | None,
    workers: int,
    delay_ms: int,
    clasificador: Clasificador,
) -> list[Resultado]:
    trabajos: list[tuple[int, str]] = []
    intento = 0

    for _ in range(repeticiones):
        for url in urls:
            intento += 1
            trabajos.append((intento, url))

    resultados: list[Resultado] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        future_map = {
            executor.submit(hacer_peticion, url, method, timeout, headers, body): (n_intento, url)
            for n_intento, url in trabajos
        }

        for future in as_completed(future_map):
            n_intento, url = future_map[future]
            status, detalle = future.result()
            resultados.append(
                Resultado(
                    intento=n_intento,
                    url=url,
                    status=status,
                    clasificacion=clasificador.clasificar(status),
                    detalle=detalle,
                )
            )
            if delay_ms > 0:
                time.sleep(delay_ms / 1000)

    resultados.sort(key=lambda r: r.intento)
    return resultados


def imprimir_resultados(resultados: list[Resultado]) -> None:
    conteo_global = Counter(r.clasificacion for r in resultados)
    por_url = defaultdict(Counter)

    print("\n=== RESULTADOS POR PETICIÓN ===")
    for r in resultados:
        por_url[r.url][r.clasificacion] += 1
        print(f"[{r.intento:03d}] {r.url} -> status={r.status} => {r.clasificacion} ({r.detalle})")

    print("\n=== RESUMEN GLOBAL ===")
    print(f"Total peticiones: {len(resultados)}")
    print(f"Válidas: {conteo_global.get('valido', 0)}")
    print(f"Inválidas: {conteo_global.get('invalido', 0)}")
    print(f"Otros estados: {conteo_global.get('otro', 0)}")

    print("\n=== RESUMEN POR URL ===")
    for url, c in por_url.items():
        total = c.get("valido", 0) + c.get("invalido", 0) + c.get("otro", 0)
        print(
            f"- {url} | total={total} | valido={c.get('valido', 0)} | "
            f"invalido={c.get('invalido', 0)} | otro={c.get('otro', 0)}"
        )


def guardar_json(resultados: list[Resultado], path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump([asdict(r) for r in resultados], f, ensure_ascii=False, indent=2)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Hace varias peticiones HTTP y muestra si cada respuesta es válida o inválida."
    )
    parser.add_argument("--url", action="append", default=[], help="URL a consultar. Repetible.")
    parser.add_argument(
        "--url-file",
        default=None,
        help="Archivo con URLs (una por línea).",
    )
    parser.add_argument("--repeat", type=int, default=1, help="Repeticiones por URL (por defecto: 1).")
    parser.add_argument("--method", default="GET", help="Método HTTP. Por defecto: GET.")
    parser.add_argument("--timeout", type=float, default=10.0, help="Timeout por petición en segundos.")
    parser.add_argument("--workers", type=int, default=4, help="Número de peticiones concurrentes.")
    parser.add_argument("--delay-ms", type=int, default=0, help="Pausa en ms entre resultados recibidos.")
    parser.add_argument("--json-body", default=None, help="Body JSON opcional.")
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        help="Header HTTP custom. Repetible (ej: --header 'Origin: https://m.vodafone.es').",
    )
    parser.add_argument(
        "--ok-codes",
        default="200,406",
        help="Códigos a clasificar como valido (ej: 200,406).",
    )
    parser.add_argument(
        "--invalid-codes",
        default="403",
        help="Códigos a clasificar como invalido (ej: 403,401).",
    )
    parser.add_argument("--out-json", default=None, help="Archivo de salida JSON con todos los resultados.")
    return parser.parse_args()


def cargar_urls(urls_cli: list[str], url_file: str | None) -> list[str]:
    urls = [u.strip() for u in urls_cli if u.strip()]
    if url_file:
        with open(url_file, "r", encoding="utf-8") as f:
            urls.extend(line.strip() for line in f if line.strip() and not line.startswith("#"))
    unique_urls = list(dict.fromkeys(urls))
    if not unique_urls:
        raise ValueError("Debes indicar al menos una URL con --url o --url-file.")
    return unique_urls


def main() -> None:
    args = parse_args()

    body = None
    if args.json_body is not None:
        json.loads(args.json_body)
        body = args.json_body

    validos = parse_status_codes(args.ok_codes) if args.ok_codes else DEFAULT_VALIDOS
    invalidos = parse_status_codes(args.invalid_codes) if args.invalid_codes else DEFAULT_INVALIDOS
    urls = cargar_urls(args.url, args.url_file)
    headers = parse_headers(args.header)

    clasificador = Clasificador(validos=validos, invalidos=invalidos)
    resultados = ejecutar(
        urls=urls,
        repeticiones=max(1, args.repeat),
        method=args.method,
        timeout=args.timeout,
        headers=headers,
        body=body,
        workers=max(1, args.workers),
        delay_ms=max(0, args.delay_ms),
        clasificador=clasificador,
    )
    imprimir_resultados(resultados)

    if args.out_json:
        guardar_json(resultados, args.out_json)
        print(f"\nResultados guardados en: {args.out_json}")


if __name__ == "__main__":
    main()
