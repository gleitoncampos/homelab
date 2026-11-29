#!/usr/bin/env python3
"""Gate das regras de alerta de métrica (docker/monitoring/swarm/alertas/).

Duas camadas, como nos outros gates deste repositório:

1. FORMA do alvo real, lida do `alertas.yml` por parse (não por cópia da lógica):
   todo alerta tem `severity` válida (decide o tópico), `summary` e `description`;
   o grupo crítico avalia a cada 15 s; o alerta do nobreak não espera (`for` 0m ou
   ausente); `AlvoFora` exclui o hulk (`role="gpu"`, sob demanda) e as status pages
   de terceiros (`statuspage_*`); toda regra tem ao menos um caso em
   `alertas_test.yml`.
2. SEMÂNTICA: `promtool check rules` e `promtool test rules` na imagem do
   Prometheus que o compose fixa (uma fonte, dois consumidores). Pula, avisando, se
   não houver docker (localmente); no CI falha.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
DIR = REPO / "docker/monitoring/swarm/alertas"
REGRAS = DIR / "alertas.yml"
TESTES = DIR / "alertas_test.yml"
COMPOSE = (REPO / "docker/monitoring/swarm/compose.yml").read_text(encoding="utf-8")

SEVERIDADES = {"critico", "aviso"}
OBRIGATORIOS = {"Watchdog", "AlvoFora", "NobreakNaBateria", "NobreakBateriaBaixa", "WanGatewayDown",
                "WanPerdaAlta", "WanTextfileParado", "DiscoQuaseCheio", "DiscoEnchendo", "MemoriaAlta",
                "NoDoSwarmSumiu"}

falhas = []


def checar(ok, msg):
    print(f"  {'OK' if ok else 'FALHOU'} {msg}")
    if not ok:
        falhas.append(msg)


for arq in (REGRAS, TESTES):
    if not arq.is_file():
        sys.exit(f"✗ {arq.name}: arquivo ausente ({arq.relative_to(REPO)})")

print("Forma das regras:")
grupos = {g["name"]: g for g in yaml.safe_load(REGRAS.read_text(encoding="utf-8"))["groups"]}
checar(set(grupos) == {"alertas-criticos", "alertas-avisos"}, f"grupos alertas-criticos e alertas-avisos ({sorted(grupos)})")
checar(grupos.get("alertas-criticos", {}).get("interval") == "15s", "grupo alertas-criticos avalia a cada 15s")
checar(grupos.get("alertas-avisos", {}).get("interval") == "1m", "grupo alertas-avisos avalia a cada 1m")

regras = {}
for g in grupos.values():
    for r in g["rules"]:
        regras.setdefault(r["alert"], []).append((g["name"], r))
checar(all(len(v) == 1 for v in regras.values()), "nenhum alertname repetido")
checar(OBRIGATORIOS <= set(regras), f"alertas obrigatórios presentes (faltam {sorted(OBRIGATORIOS - set(regras))})")
for nome, [(grupo, r)] in ((n, v) for n, v in regras.items() if len(v) == 1):
    sev = (r.get("labels") or {}).get("severity")
    ann = r.get("annotations") or {}
    checar(sev in SEVERIDADES, f"{nome}: severity válida ({sev})")
    checar(bool(ann.get("summary")) and bool(ann.get("description")), f"{nome}: summary e description")
    if grupo == "alertas-criticos":
        checar(sev == "critico", f"{nome}: no grupo crítico a severity é critico")

if "NobreakNaBateria" in regras:
    _r = regras["NobreakNaBateria"][0][1]
    checar(_r.get("for", "0m") in ("0m", "0s", 0), f"NobreakNaBateria sem espera (for={_r.get('for', 'ausente')})")

if "AlvoFora" in regras:
    _e = regras["AlvoFora"][0][1]["expr"]
    checar(re.search(r'role\s*!=\s*"gpu"|role\s*!~\s*"[^"]*gpu[^"]*"', _e) is not None,
           "AlvoFora exclui role=gpu (hulk, sob demanda)")
    checar(re.search(r'job\s*!~\s*"statuspage_[^"]*"', _e) is not None, "AlvoFora exclui os jobs statuspage_*")

print("Cobertura dos testes:")
_testado = set()
for t in yaml.safe_load(TESTES.read_text(encoding="utf-8"))["tests"]:
    for a in t.get("alert_rule_test", []):
        _testado.add(a["alertname"])
checar(set(regras) <= _testado, f"todo alerta tem caso em alertas_test.yml (sem teste: {sorted(set(regras) - _testado)})")
checar(_testado <= set(regras), f"todo caso aponta para alerta que existe (órfãos: {sorted(_testado - set(regras))})")

if shutil.which("docker") is None:
    if os.environ.get("CI"):
        sys.exit("✗ docker ausente no CI — o gate do promtool não pode ser pulado")
    print("  ! docker ausente — promtool pulado (localmente; no CI falha)")
    if falhas:
        sys.exit(f"\n✗ gates-alertas: {len(falhas)} falha(s)")
    sys.exit(0)

_img = re.search(r"quay\.io/prometheus/prometheus:v[0-9.]+", COMPOSE)
if _img is None:
    sys.exit("✗ não achei a imagem do Prometheus no compose")
IMG = _img.group(0)

print("promtool:")
for etapa, args in (("check rules", ["check", "rules", "/t/alertas.yml"]),
                    ("test rules", ["test", "rules", "/t/alertas_test.yml"])):
    r = subprocess.run(["docker", "run", "--rm", "-v", f"{DIR}:/t:ro", "--entrypoint", "promtool", IMG, *args],
                       capture_output=True, text=True)
    saida = (r.stdout + r.stderr).strip()
    checar(r.returncode == 0 and ("SUCCESS" in saida), f"promtool {etapa} ({'ok' if r.returncode == 0 else saida[-1500:]})")

if falhas:
    sys.exit(f"\n✗ gates-alertas: {len(falhas)} falha(s)")
print("\n✓ gates-alertas")
