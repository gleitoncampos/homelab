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
- toda `${VAR}` do compose vem do stack_env do 15;
- Firefox isolado: só na traefik_firefox (internal, criada pelo 02, sem
  attachable), onde só entram ele, o firefox-proxy e o Traefik, em todo o repo;
  o proxy é a única ponte para fora e nega destino interno pelo IP resolvido
  (squid `dst`), com `deny interno` antes de qualquer `allow`; o 15 grava a
  config e barra traefik_admin_cidrs dentro do pool das overlays.
"""
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
falhas = []
FERRAMENTAS = {"it-tools", "omnitools", "stirling-pdf", "librespeed", "web-check", "mermaid", "firefox"}
INTERNO = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "0.0.0.0/8",
           "169.254.0.0/16", "100.64.0.0/10", "::1", "fc00::/7", "fe80::/10"]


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

checar(set(svcs) == FERRAMENTAS | {"sablier", "firefox-proxy"},
       f"serviços sablier + firefox-proxy + ferramentas (achado: {sorted(svcs)})")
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

# Firefox isolado.
ff = svcs.get("firefox") or {}
fp = svcs.get("firefox-proxy") or {}
fpd = fp.get("deploy") or {}
checar(ff.get("networks") == ["traefik_firefox"], "firefox: só na traefik_firefox")
checar("traefik.swarm.network=traefik_firefox" in ((ff.get("deploy") or {}).get("labels") or []),
       "firefox: Traefik o alcança pela traefik_firefox")
checar(set(fp.get("networks") or []) == {"traefik_firefox", "firefox_saida"}, "firefox-proxy: traefik_firefox + firefox_saida")
checar(re.search(r"@sha256:[0-9a-f]{64}$", fp.get("image", "")), "firefox-proxy: imagem por tag + digest")
checar(fpd.get("replicas") == 0 and "sablier.group=firefox" in (fpd.get("labels") or [])
       and "sablier.enable=true" in (fpd.get("labels") or []), "firefox-proxy: replicas 0, liga junto no grupo firefox")
checar(not any(l.startswith("traefik.") for l in fpd.get("labels") or []), "firefox-proxy: sem rota no Traefik")
checar((fpd.get("placement") or {}).get("constraints") == ["node.role == manager"], "firefox-proxy: no manager (config do 15)")
checar("/srv/containers/tools/firefox-proxy/squid.conf:/etc/squid/squid.conf:ro" in (fp.get("volumes") or []),
       "firefox-proxy: squid.conf só leitura")
checar(all(isinstance(v, dict) and v.get("type") == "tmpfs" for v in ff.get("volumes") or []),
       "firefox: só tmpfs (perfil descartável)")
fenv = ff.get("environment") or {}
for pref in ('network.proxy.type=1', 'network.proxy.http="tools_firefox-proxy"', 'network.proxy.http_port=3128',
             'network.proxy.ssl="tools_firefox-proxy"', 'network.proxy.ssl_port=3128'):
    checar(pref in fenv.values(), f"firefox: {pref}")
checar(stack == "tools", "stack tools (o nome tools_firefox-proxy das preferências depende dele)")
redes_c = compose.get("networks") or {}
checar((redes_c.get("traefik_firefox") or {}).get("external") is True, "traefik_firefox externa (do 02)")
checar((redes_c.get("firefox_saida") or {}).get("internal") is not True, "firefox_saida com saída (só o proxy)")
# Quem entra na traefik_firefox, em todo compose do repo: só firefox, proxy e Traefik.
membros = set()
for c in sorted(REPO.glob("docker/**/compose*.yml")):
    for nome, s in ((yaml.safe_load(c.read_text(encoding="utf-8")) or {}).get("services") or {}).items():
        r = s.get("networks") or []
        if "traefik_firefox" in (r if isinstance(r, list) else list(r)):
            membros.add(f"{c.relative_to(REPO).parts[1]}/{nome}")
checar(membros == {"tools/firefox", "tools/firefox-proxy", "traefik/traefik"},
       f"traefik_firefox: só firefox, firefox-proxy e Traefik (achado: {sorted(membros)})")

squid = ler("IaC/ansible/files/tools/squid/squid.conf")
linhas = [l.split("#")[0].strip() for l in squid.splitlines() if l.split("#")[0].strip()]
dst = {v for l in linhas if l.startswith("acl interno dst ") for v in l.split()[3:]}
checar(set(INTERNO) <= dst, f"squid: acl interno cobre {INTERNO}")
acessos = [l for l in linhas if l.startswith("http_access ")]
checar("::ffff:0:0/96" not in dst,
       "squid: sem ::ffff:0:0/96 (casa todo IPv4 e nega a saída inteira)")
checar("http_access deny interno" in acessos, "squid: deny interno")
i_allow = [i for i, l in enumerate(acessos) if l.startswith("http_access allow")]
checar(acessos.index("http_access deny interno") < min(i_allow, default=0) if "http_access deny interno" in acessos else False,
       "squid: deny interno antes de qualquer allow")
checar(acessos and acessos[-1] == "http_access deny all", "squid: termina em deny all")
checar("http_port 3128" in linhas, "squid: porta 3128 (a das preferências do Firefox)")
checar(not any("cache_dir" in l for l in linhas) and "cache deny all" in linhas, "squid: sem cache")
t15 = p15.get("tasks") or []
checar(any((t.get("ansible.builtin.copy") or {}).get("src", "").endswith("files/tools/squid/squid.conf")
           and (t.get("ansible.builtin.copy") or {}).get("dest") == "/srv/containers/tools/firefox-proxy/" for t in t15),
       "15 grava o squid.conf em /srv/containers/tools/firefox-proxy/")
checar(any("traefik_admin_cidrs" in str((t.get("ansible.builtin.assert") or {}).get("that")) for t in t15),
       "15 barra traefik_admin_cidrs dentro do pool das overlays")
checar(any("/[0-7]$" in str((t.get("ansible.builtin.assert") or {}).get("that")) for t in t15),
       "15 barra traefik_admin_cidrs com prefixo < 8 (supernet de 10.0.0.0/8)")
checar(any("_tools_ff_internal.stdout | trim == 'true'" in str((t.get("ansible.builtin.assert") or {}).get("that"))
           for t in t15), "15 exige traefik_firefox internal (rede existente não muda)")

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
checar(((mw.get("sablier-firefox") or {}).get("plugin") or {}).get("sablier", {}).get("keepAliveInterval") == "1m",
       "sablier-firefox: keepAliveInterval (noVNC é WebSocket longo, sem request novo)")

comum = yaml.safe_load(ler("IaC/ansible/inventories/_common/all.yml")) or {}
checar(any(f.get("src") == "sablier.yml.j2" and f.get("dest") == "/srv/containers/traefik/config/sablier.yml"
           for f in comum.get("traefik_sidecar_files") or []), "traefik_sidecar_files entrega sablier.yml")

traefik = ((yaml.safe_load(ler("docker/traefik/swarm/compose.yml")) or {}).get("services") or {}).get("traefik") or {}
cmd = traefik.get("command") or []
checar("--experimental.plugins.sablier.modulename=github.com/sablierapp/sablier-traefik-plugin" in cmd
       and "--experimental.plugins.sablier.version=v1.5.1" in cmd, "Traefik: plugin sablier v1.5.1")
checar(any(re.fullmatch(r"--experimental\.plugins\.sablier\.hash=[0-9a-f]{64}", str(c)) for c in cmd),
       "Traefik: plugin sablier com hash sha256 do zip")
checar(any(isinstance(v, dict) and v.get("type") == "tmpfs" and v.get("target") == "/plugins-storage"
           for v in traefik.get("volumes") or []), "Traefik: tmpfs em /plugins-storage (uid 65532 não grava em /)")
checar("traefik_sablier" in (traefik.get("networks") or []), "Traefik: na rede traefik_sablier")
checar("traefik_firefox" in (traefik.get("networks") or []), "Traefik: na rede traefik_firefox")

play02 = yaml.safe_load(ler("IaC/ansible/playbooks/02-bootstrap-cluster.yml")) or []
redes = [(t.get("community.docker.docker_network") or {}) for p in play02 for t in p.get("tasks") or []]
checar(any(r.get("name") == "traefik_sablier" and r.get("attachable") is False for r in redes),
       "02 cria traefik_sablier sem attachable")
checar(any(r.get("name") == "traefik_firefox" and r.get("attachable") is False and r.get("internal") is True
           for r in redes), "02 cria traefik_firefox internal, sem attachable")

if falhas:
    sys.exit(f"\n✗ gates-tools: {len(falhas)} falha(s)")
print("\n✓ gates-tools")
