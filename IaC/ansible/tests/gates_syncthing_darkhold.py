#!/usr/bin/env python3
"""Gate do Syncthing do cofre (docker/_catalog/syncthing-darkhold/swarm/).

Trava o que, se mudar, quebra em silêncio:
- tag fixa, sem root, raiz read_only e `cap_drop: [ALL]`;
- a GUI sem porta publicada, só pelo Traefik atrás de `rede-admin@file`;
- só a porta do protocolo, em modo host, fora das 22000/22001 das outras
  instâncias (docker/_catalog/syncthing/) e com a interna igual à publicada:
  o Syncthing anuncia a porta em que escuta;
- banco e chaves no disco local do node01, o share só como pasta sincronizada;
- o .stignore deixa de fora o que não pode ir ao PC: originais (/Brutos), a
  trava e os lotes do gravador da agenda e a lixeira do Samba (/.recycle).
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
DIR = "docker/_catalog/syncthing-darkhold/swarm"
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(caminho, rel):
    checar(caminho.is_file(), f"existe {rel}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


# --- compose ---
texto = ler(REPO / DIR / "compose.yml", f"{DIR}/compose.yml")
compose = yaml.safe_load(texto) if texto else {}
svcs = compose.get("services") or {}
checar(set(svcs) == {"syncthing-darkhold"}, f"um serviço, syncthing-darkhold (achado: {sorted(svcs)})")
s = svcs.get("syncthing-darkhold") or {}
dep = s.get("deploy") or {}
lim = (dep.get("resources") or {}).get("limits") or {}

checar(re.fullmatch(r"syncthing/syncthing:\d+\.\d+(\.\d+)?", str(s.get("image"))) is not None,
       f"imagem syncthing/syncthing com tag de versão (achado: {s.get('image')})")
checar(str(s.get("user")) == "1000:1000", "user 1000:1000 (dono do share no mount)")
checar(s.get("read_only") is True and s.get("cap_drop") == ["ALL"], "read_only e cap_drop [ALL]")
checar(dep.get("mode") == "replicated" and dep.get("replicas") == 1, "uma réplica")
checar([str(c) for c in (dep.get("placement") or {}).get("constraints") or []] == ["node.hostname == docker-swarm-node01"],
       "constraint no node01 (o único com o share darkhold)")
checar(bool(lim.get("cpus")) and bool(lim.get("memory")) and bool(lim.get("pids")), "limits cpus, memory e pids")
checar("/rest/noauth/health" in str((s.get("healthcheck") or {}).get("test")), "healthcheck em /rest/noauth/health")
checar(not s.get("labels"), "label só em deploy.labels")
checar(s.get("networks") == ["traefik_public"] and ((compose.get("networks") or {}).get("traefik_public") or {}).get("external") is True,
       "só traefik_public, externa")

portas = sorted((p.get("published"), p.get("target"), p.get("protocol"), p.get("mode"))
                for p in s.get("ports") or [] if isinstance(p, dict))
ESP_P = sorted([(22002, 22002, "tcp", "host"), (22002, 22002, "udp", "host")])
checar(portas == ESP_P and len(portas) == len(s.get("ports") or []),
       f"portas: só o protocolo, interna igual à publicada, modo host, sem a GUI nem descoberta local (achado: {portas})")

vols = [v for v in s.get("volumes") or [] if isinstance(v, str)]
checar(sorted(vols) == sorted(["/srv/containers/syncthing-darkhold/config:/var/syncthing/config",
                               "/mnt/darkhold:/var/syncthing/darkhold"]),
       f"config local em /srv/containers, share como pasta (achado: {vols})")
tmp = [v for v in s.get("volumes") or [] if isinstance(v, dict)]
checar(tmp == [{"type": "tmpfs", "target": "/tmp"}], "tmpfs em /tmp (raiz read_only)")

env = {k: str(v) for k, v in (s.get("environment") or {}).items()}
checar(env == {"STGUIAPIKEY": "${STGUIAPIKEY}", "STNODEFAULTFOLDER": "true"},
       f"environment: chave da API do 04 e sem pasta padrão (achado: {sorted(env)})")

lbs = dict(str(x).split("=", 1) for x in dep.get("labels") or [])
R = "traefik.http.routers.syncthing-darkhold."
ESP_LB = {"traefik.enable": "true", R + "rule": 'Host("${FQDN}")', R + "entrypoints": "websecure",
          R + "tls.certresolver": "cloudflare", R + "middlewares": "rede-admin@file", R + "service": "syncthing-darkhold",
          "traefik.http.services.syncthing-darkhold.loadbalancer.server.port": "8384"}
checar(lbs == ESP_LB, f"labels do Traefik (sobra/diverge: {sorted(set(lbs.items()) ^ set(ESP_LB.items()))})")
checar(":-" not in texto and ":?" not in texto, "nenhum `${VAR:-padrão}`")

# --- .stignore ---
ign = [x.strip() for x in ler(REPO / DIR / "stignore", f"{DIR}/stignore").splitlines()]
regras = {x for x in ign if x and not x.startswith("//")}
for r in ("/Brutos", "/_scripts", "/.scf/trava", "/.scf/trava.orfa-*", "/.scf/lotes", "/.scf/antes", ".*.scf-tmp", "/.recycle"):
    checar(r in regras, f"stignore ignora {r}")
checar(not any(x.startswith("!") for x in regras), "stignore sem exceção (!)")

if falhas:
    print(f"\n{len(falhas)} FALHOU")
    sys.exit(1)
print("\nsyncthing-darkhold: tudo OK")
