#!/usr/bin/env python3
"""Gate da stack socket-proxy (docker/socket-proxy/swarm/compose.yml).

Trava o desenho do plano de 25/12/2026 (agentes no Swarm): `ro` é global e só
lê (POST=0); `orca-api` fica com 1 réplica, consumida pelo Orca da stack vision, presa ao nó com a label homelab.vision,
pode criar container, mas não toca exec, swarm, secrets, configs, plugins nem
system. `sablier-api` (1 réplica, manager) só liga/desliga serviço para o Sablier
da stack tools: SERVICES, EVENTS e POST, nada de container, imagem ou rede.
Nenhum publica porta; o socket entra `:ro`, o rootfs é
read_only e sem capability. O 02.3 faz o deploy.
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
COMPOSE = "docker/socket-proxy/swarm/compose.yml"
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def env_dict(svc):
    env = svc.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    return {k: str(v) for k, v in env.items()}


caminho = REPO / COMPOSE
checar(caminho.is_file(), f"existe {COMPOSE}")
compose = yaml.safe_load(caminho.read_text(encoding="utf-8")) if caminho.is_file() else {}
svcs = compose.get("services") or {}
redes = compose.get("networks") or {}
play02 = (RAIZ / "playbooks" / "02-bootstrap-cluster.yml").read_text(encoding="utf-8")

checar(set(svcs) == {"ro", "orca-api", "sablier-api"}, f"serviços ro, orca-api e sablier-api (achado: {sorted(svcs)})")
for n, s in svcs.items():
    checar(re.fullmatch(r"ghcr\.io/gleitoncampos/docker-socket-proxy:[^@]+@sha256:[0-9a-f]{64}", s.get("image", "")),
           f"{n}: imagem da fábrica com tag + digest")
    checar("/var/run/docker.sock:/var/run/docker.sock:ro" in (s.get("volumes") or []), f"{n}: socket :ro")
    checar(s.get("read_only") is True and s.get("cap_drop") == ["ALL"], f"{n}: read_only e cap_drop ALL")
    checar("security_opt" not in s, f"{n}: nenhum security_opt (o stack deploy descarta)")
    checar("tmpfs" not in s, f"{n}: nenhuma chave tmpfs (o stack deploy descarta)")
    tmpfs = {v.get("target") for v in (s.get("volumes") or []) if isinstance(v, dict) and v.get("type") == "tmpfs"}
    checar({"/run", "/tmp"} <= tmpfs, f"{n}: tmpfs em /run e /tmp via volumes")
    checar("ports" not in s, f"{n}: sem porta publicada")
    proibidas = {"EXEC", "SWARM", "SECRETS", "CONFIGS", "PLUGINS", "SYSTEM"}
    if n == "orca-api":
        proibidas |= {"SERVICES", "TASKS", "NODES"}
    if n == "sablier-api":
        proibidas |= {"CONTAINERS", "IMAGES", "NETWORKS", "VOLUMES", "TASKS", "NODES", "INFO"}
    for k in sorted(proibidas):
        checar(env_dict(s).get(k, "0") == "0", f"{n}: {k}=0")

if {"ro", "orca-api"} <= set(svcs):
    checar(env_dict(svcs["ro"]).get("POST") == "0", "ro: POST=0")
    checar((svcs["ro"].get("deploy") or {}).get("mode") == "global", "ro: global")
    dep = svcs["orca-api"].get("deploy") or {}
    checar(dep.get("replicas") == 1, "orca-api: 1 réplica para o Orca da stack vision")
    checar((dep.get("placement") or {}).get("constraints") == ["node.labels.homelab.vision == true"],
           "orca-api: preso ao nó vision")

if "sablier-api" in svcs:
    dep = svcs["sablier-api"].get("deploy") or {}
    checar(dep.get("replicas") == 1, "sablier-api: 1 réplica para o Sablier")
    checar((dep.get("placement") or {}).get("constraints") == ["node.role == manager"],
           "sablier-api: preso ao manager (API de serviços)")
    checar(svcs["sablier-api"].get("networks") == ["socket_proxy_sablier"], "sablier-api: só a rede dele")

sab = redes.get("socket_proxy_sablier") or {}
checar(sab.get("internal") is True and not sab.get("attachable"), "rede do sablier: internal, sem attachable")
orca = redes.get("socket_proxy_orca") or {}
checar(orca.get("internal") is True and orca.get("attachable") is True, "rede do orca: internal + attachable")
checar((redes.get("socket_proxy_ro") or {}).get("internal") is True, "rede ro: internal")
checar('stack_compose_path: "docker/socket-proxy/swarm/compose.yml"' in play02, "02 faz o deploy da stack")

if falhas:
    sys.exit(f"\n✗ gates-socket-proxy: {len(falhas)} falha(s)")
print("\n✓ gates-socket-proxy")
