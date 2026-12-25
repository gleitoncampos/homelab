#!/usr/bin/env python3
"""Gate do CT do Hermes (CT LXC com o Hermes Agent): inventário e defaults.

Trava o que o playbook do Hermes consome: o CT do Hermes fica FORA do grupo
`homelab` (01-bootstrap-os e Swarm nunca o tocam), os defaults `hermes_*` existem
sem dado real e sem segredo, e o `99-local.yml` dele aparece no clone do Orca.
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(rel):
    caminho = RAIZ / rel
    checar(caminho.is_file(), f"existe {rel}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


# --- Inventário ---
exemplo = ler("inventories/prod/hosts.ini.example")
checar(re.search(r"^\[hermes\]\n[a-z0-9-]+ ansible_host=<", exemplo, re.M) is not None,
       "host do Hermes no grupo hermes (placeholder)")
filhos = re.search(r"^\[homelab:children\]\n((?:[a-z_]+\n)+)", exemplo, re.M)
checar(filhos is not None and "hermes" not in filhos.group(1).split(), "hermes NÃO é filho de homelab")

# --- Defaults ---
d = yaml.safe_load(ler("inventories/prod/group_vars/hermes/10-defaults.yml")) or {}
for k in ("hermes_hostname", "hermes_vmid", "hermes_modelo", "hermes_webapp_usuario"):
    checar(d.get(k) == "TROCAR", f"{k} é TROCAR")
checar(d.get("hermes_usuario") == "hermes", "hermes_usuario: hermes")
checar(re.fullmatch(r"[0-9a-f]{64}", str(d.get("hermes_instalador_sha256", ""))) is not None,
       "sha256 do instalador fixo")
segredos = ("hermes_api_key", "hermes_webapp_senha_hash", "hermes_webapp_segredo")
checar(not any(k in d for k in segredos), "segredos fora dos defaults (só no vault)")
exemplo_vault = ler("inventories/vault.yml.example")
for k in segredos:
    checar(re.search(rf"^{k}:", exemplo_vault, re.M) is not None, f"vault.yml.example declara {k}")

comum = yaml.safe_load(ler("inventories/_common/all.yml")) or {}
checar(comum.get("hermes_porta") == 9120, "hermes_porta: 9120 em _common/all.yml")
orca = yaml.safe_load(ler("inventories/prod/group_vars/orca/10-defaults.yml")) or {}
checar("IaC/ansible/inventories/prod/group_vars/hermes/99-local.yml" in orca.get("orca_arquivos_locais", []),
       "99-local do Hermes visível no clone do Orca")

sys.exit(1 if falhas else 0)
