#!/usr/bin/env python3
"""Gate da stack tools (docker/tools/swarm/compose.yml, deploy no 15).

Trava o que, se mudar, quebra em silêncio:
- ferramentas com `replicas: 0`, `sablier.enable=true` e grupo = nome do serviço
  (o redeploy não as liga; o Sablier as acha);
- `traefik.swarm.lbswarm=true` (sem ele a rota some com 0 tasks) e middlewares
  `rede-admin@file` antes do `sablier-<serviço>@file`;
- ferramentas no nó do 15 (`tools_no`); Sablier no manager, pelo socket-proxy,
  sem montar o socket;
- middleware de cada grupo renderizado no file provider, com a URL do serviço
  `<stack_name>_sablier`; o 02 o entrega pela traefik_sidecar_files;
- Traefik com o plugin na v1.5.1 (a v1.6 exige Traefik >= 3.8), tmpfs em
  /plugins-storage e a rede traefik_sablier, criada pelo 02 sem attachable;
- toda `${VAR}` do compose vem do stack_env do 15.
"""
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
falhas = []
FERRAMENTAS = {"it-tools", "omnitools", "stirling-pdf"}


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(rel):
    p = REPO / rel
    checar(p.is_file(), f"existe {rel}")
    return p.read_text(encoding="utf-8") if p.is_file() else ""


compose_txt = ler("docker/tools/swarm/compose.yml")
compose = yaml.safe_load(compose_txt) or {}
svcs = compose.get("services") or {}
play15 = yaml.safe_load(ler("IaC/ansible/playbooks/15-stack-tools.yml")) or [{}]
p15 = play15[0]
tools_no = (p15.get("vars") or {}).get("tools_no")
deploy = [t for t in p15.get("tasks") or [] if (t.get("vars") or {}).get("stack_compose_path")]
checar(len(deploy) == 1 and deploy[0]["vars"]["stack_compose_path"] == "docker/tools/swarm/compose.yml",
       "15 faz o deploy de docker/tools/swarm/compose.yml")
dv = deploy[0]["vars"] if deploy else {}
stack = dv.get("stack_name")

checar(set(svcs) == FERRAMENTAS | {"sablier"}, f"serviços sablier + ferramentas (achado: {sorted(svcs)})")
for n in sorted(FERRAMENTAS & set(svcs)):
    s = svcs[n]
    d = s.get("deploy") or {}
    labels = d.get("labels") or []
    checar(re.search(r":[^@/]+@sha256:[0-9a-f]{64}$", s.get("image", "")), f"{n}: imagem por tag + digest")
    checar(d.get("replicas") == 0, f"{n}: replicas 0 (quem liga é o Sablier)")
    checar((d.get("placement") or {}).get("constraints") == [f"node.hostname == {tools_no}"],
           f"{n}: preso ao tools_no do 15 ({tools_no})")
    checar("sablier.enable=true" in labels and f"sablier.group={n}" in labels, f"{n}: sablier.enable e grupo {n}")
    checar("traefik.swarm.lbswarm=true" in labels, f"{n}: lbswarm (rota não some com 0 tasks)")
    checar(f"traefik.http.routers.{n}.middlewares=rede-admin@file,sablier-{n}@file" in labels,
           f"{n}: rede-admin antes do sablier-{n}")
    checar("ports" not in s, f"{n}: sem porta publicada")
    checar((d.get("resources") or {}).get("limits", {}).get("memory"), f"{n}: limite de memória")
checar("healthcheck" in (svcs.get("stirling-pdf") or {}), "stirling-pdf: healthcheck (o Sablier espera a JVM)")

sab = svcs.get("sablier") or {}
sd = sab.get("deploy") or {}
checar(re.search(r"@sha256:[0-9a-f]{64}$", sab.get("image", "")), "sablier: imagem por tag + digest")
checar((sd.get("placement") or {}).get("constraints") == ["node.role == manager"], "sablier: no manager")
checar((sab.get("environment") or {}).get("DOCKER_HOST") == "tcp://socket-proxy_sablier-api:2375",
       "sablier: DOCKER_HOST no socket-proxy")
checar(not any("docker.sock" in str(v) for v in sab.get("volumes") or []), "sablier: sem o socket montado")
checar(set(sab.get("networks") or []) == {"traefik_sablier", "socket_proxy_sablier"},
       "sablier: só traefik_sablier e socket_proxy_sablier")
checar("--provider.name=docker_swarm" in (sab.get("command") or []), "sablier: provider docker_swarm")

vars_compose = set(re.findall(r"\$\{([A-Z_]+)", compose_txt))
vars_env = {e["name"] for e in dv.get("stack_env") or []}
checar(vars_compose and vars_compose == vars_env, f"variáveis do compose = stack_env do 15 ({sorted(vars_compose)})")

# Middlewares: renderiza o template e confere um por grupo, na URL do Sablier.
ler("docker/traefik/swarm/sablier.yml.j2")
env = Environment(loader=FileSystemLoader(str(REPO / "docker/traefik/swarm")), undefined=StrictUndefined)
mw = (yaml.safe_load(env.get_template("sablier.yml.j2").render()) or {}).get("http", {}).get("middlewares", {})
checar(set(mw) == {f"sablier-{n}" for n in FERRAMENTAS}, f"um middleware por ferramenta (achado: {sorted(mw)})")
for nome, m in sorted(mw.items()):
    cfg = (m.get("plugin") or {}).get("sablier") or {}
    checar(cfg.get("group") == nome.removeprefix("sablier-"), f"{nome}: grupo igual ao serviço")
    checar(cfg.get("sablierUrl") == f"http://{stack}_sablier:10000", f"{nome}: URL do serviço {stack}_sablier")
    checar("dynamic" in cfg and "blocking" not in cfg, f"{nome}: só dynamic (blocking não é confiável no Swarm)")

comum = yaml.safe_load(ler("IaC/ansible/inventories/_common/all.yml")) or {}
checar(any(f.get("src") == "sablier.yml.j2" and f.get("dest") == "/srv/containers/traefik/config/sablier.yml"
           for f in comum.get("traefik_sidecar_files") or []), "traefik_sidecar_files entrega sablier.yml")

traefik = ((yaml.safe_load(ler("docker/traefik/swarm/compose.yml")) or {}).get("services") or {}).get("traefik") or {}
cmd = traefik.get("command") or []
checar("--experimental.plugins.sablier.modulename=github.com/sablierapp/sablier-traefik-plugin" in cmd
       and "--experimental.plugins.sablier.version=v1.5.1" in cmd, "Traefik: plugin sablier v1.5.1")
checar(any(isinstance(v, dict) and v.get("type") == "tmpfs" and v.get("target") == "/plugins-storage"
           for v in traefik.get("volumes") or []), "Traefik: tmpfs em /plugins-storage (uid 65532 não grava em /)")
checar("traefik_sablier" in (traefik.get("networks") or []), "Traefik: na rede traefik_sablier")

play02 = yaml.safe_load(ler("IaC/ansible/playbooks/02-bootstrap-cluster.yml")) or []
redes = [(t.get("community.docker.docker_network") or {}) for p in play02 for t in p.get("tasks") or []]
checar(any(r.get("name") == "traefik_sablier" and r.get("attachable") is False for r in redes),
       "02 cria traefik_sablier sem attachable")

if falhas:
    sys.exit(f"\n✗ gates-tools: {len(falhas)} falha(s)")
print("\n✓ gates-tools")
