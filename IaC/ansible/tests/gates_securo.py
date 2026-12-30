#!/usr/bin/env python3
"""Gate do Securo (docker/_catalog/securo/swarm/compose.yml).

Cada bloco trava uma decisão do desenho (Frentes/homelab/desenho-2026-11-30-securo.md):
tag fixa, nenhuma porta publicada, as duas rotas atrás de `rede-admin@file`,
agentes/MCP/plugins ligados com o isolamento do `plugins-runner` que sobrevive
ao `docker stack deploy`, `migrate` de execução única e dados só em
/srv/containers/securo/. O compose é lido já com as âncoras (`<<:`) resolvidas.
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
REPO = RAIZ.parents[1]
COMPOSE = "docker/_catalog/securo/swarm/compose.yml"
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(caminho, rel):
    checar(caminho.is_file(), f"existe {rel}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


texto = ler(REPO / COMPOSE, COMPOSE)
compose = yaml.safe_load(texto) if texto else {}
svcs = compose.get("services") or {}

ESPERADOS = {"frontend", "backend", "migrate", "celery-worker", "celery-beat", "mcp-server",
             "plugins-runner", "plugins-egress", "db", "redis"}
checar(set(svcs) == ESPERADOS, f"serviços da stack (achado: {sorted(svcs)})")
checar("profiles:" not in texto, "nenhum `profiles:` (os serviços opcionais sobem sempre)")
checar(all("depends_on" not in s and "extra_hosts" not in s and "restart" not in s for s in svcs.values()),
       "sem depends_on, extra_hosts e restart (não existem no Swarm)")

# Contrato com a Task 3: as variáveis que o playbook 04 preenche, nem uma a mais.
CONSUMIDAS = {"FQDN", "FQDN_MCP", "POSTGRES_PASSWORD", "SECRET_KEY", "AGENTS_MCP_JWT_SECRET",
              "PLUGINS_RUNNER_TOKEN", "PLUGINS_EGRESS_SECRET", "PLUGGY_CLIENT_ID", "PLUGGY_CLIENT_SECRET",
              "SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "EMAIL_FROM",
              "REGISTRATION_ENABLED", "OLLAMA_URL"}
interp = set(re.findall(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)", texto))
checar(interp == CONSUMIDAS, f"interpolações = as 16 da Task 3 (sobra: {sorted(interp - CONSUMIDAS)}, "
       f"falta: {sorted(CONSUMIDAS - interp)})")
checar(":-" not in texto and ":?" not in texto, "nenhum `${VAR:-padrão}`: segredo vazio não vira valor público")

# 1. Imagens da fábrica, por tag e digest (F6). O digest inteiro não vai
# literal aqui (o pre-commit barra hex de 64): forma completa + 12 primeiros.
BACKEND = ("ghcr.io/gleitoncampos/securo-backend:0.27.0", "7fec757c812d")
IMAGENS = {"frontend": ("ghcr.io/gleitoncampos/securo-frontend:0.27.0", "89ca024b1bf7"),
           "db": ("ghcr.io/gleitoncampos/pgvector:0.8.7-pg16-bookworm", "76b79d2d1f0d"),
           "redis": ("ghcr.io/gleitoncampos/redis:8.12.1-alpine", "62eb399206cc")}
for nome in ESPERADOS:
    img = str((svcs.get(nome) or {}).get("image"))
    ref, dig = IMAGENS.get(nome, BACKEND)
    checar(re.fullmatch(re.escape(f"{ref}@sha256:{dig}") + "[0-9a-f]{52}", img) is not None,
           f"{nome}: imagem {ref}@sha256:{dig}… (achado: {img})")

# 2. Nenhuma porta publicada.
com_porta = sorted(n for n, s in svcs.items() if "ports" in s)
checar(not com_porta, f"nenhum serviço com ports: (achado: {com_porta})")

# 3. Exatamente dois routers, ambos atrás de rede-admin@file.
routers = {}
for nome, s in svcs.items():
    checar(not any("traefik." in str(lb) for lb in s.get("labels") or []),
           f"{nome}: label do Traefik só em deploy.labels (o provider swarm não lê o do container)")
    for lb in (s.get("deploy") or {}).get("labels") or []:
        if "traefik." in str(lb):
            checar(nome in ("frontend", "mcp-server") and not re.match(r"traefik\.(tcp|udp)\.", str(lb)),
                   f"{nome}: label do Traefik só HTTP e só no frontend e no mcp-server ({lb})")
        m = re.match(r"traefik\.http\.routers\.([^.]+)\.(.+?)=(.*)$", str(lb))
        if m:
            routers.setdefault(m.group(1), {})[m.group(2)] = (nome, m.group(3))
checar(set(routers) == {"securo", "securo-mcp"}, f"routers = securo e securo-mcp (achado: {sorted(routers)})")
for r, svc, fqdn in (("securo", "frontend", "${FQDN}"), ("securo-mcp", "mcp-server", "${FQDN_MCP}")):
    cfg = routers.get(r, {})
    checar(cfg.get("middlewares", (None, None))[1] == "rede-admin@file", f"router {r}: middlewares=rede-admin@file")
    checar(cfg.get("tls.certresolver", (None, None))[1] == "cloudflare", f"router {r}: certresolver=cloudflare")
    checar(fqdn in str(cfg.get("rule", (None, ""))[1]) and cfg.get("rule", (None,))[0] == svc,
           f"router {r}: Host({fqdn}) no serviço {svc}")
    checar("traefik_public" in ((svcs.get(svc) or {}).get("networks") or []), f"{svc} na traefik_public")

# 4. Ambiente do backend (âncora em todos os serviços que usam a imagem com o app).
COM_APP = ("backend", "migrate", "celery-worker", "celery-beat", "mcp-server")
for nome in COM_APP:
    env = (svcs.get(nome) or {}).get("environment") or {}
    checar(env.get("REQUIRE_SECRET_KEY") == "true" and env.get("AGENTS_ENABLED") == "true"
           and env.get("PLUGINS_ENABLED") == "true",
           f"{nome}: REQUIRE_SECRET_KEY, AGENTS_ENABLED e PLUGINS_ENABLED = \"true\"")
    checar(env.get("AGENTS_MCP_ALLOWED_ORIGINS") == "", f"{nome}: AGENTS_MCP_ALLOWED_ORIGINS vazio")
    checar(env.get("REGISTRATION_ENABLED") == "${REGISTRATION_ENABLED}", f"{nome}: REGISTRATION_ENABLED do inventário")
    checar(env.get("AGENTS_OLLAMA_BASE_URL") == "${OLLAMA_URL}"
           and env.get("PLUGINS_RUNNER_URL") == "http://plugins-runner:8090"
           and env.get("FRONTEND_URL") == "https://${FQDN}",
           f"{nome}: Ollama, runner e FRONTEND_URL apontados")
    checar("MANAGED_INSTANCE" not in env, f"{nome}: sem MANAGED_INSTANCE (chave vazia herdaria do ambiente)")
fe = (svcs.get("frontend") or {}).get("environment") or {}
checar(fe.get("BACKEND_URL") == "http://backend:8000" and fe.get("FRONTEND_URL") == "https://${FQDN}",
       "frontend: BACKEND_URL e FRONTEND_URL")

# 5. Isolamento dos plugins.
redes = compose.get("networks") or {}
pl = redes.get("plugins") or {}
checar(pl.get("driver") == "overlay" and pl.get("internal") is True, "rede plugins: overlay e internal: true")
run = svcs.get("plugins-runner") or {}
checar(run.get("networks") == ["plugins"], f"plugins-runner só na rede plugins (achado: {run.get('networks')})")
checar(run.get("read_only") is True and run.get("cap_drop") == ["ALL"] and run.get("init") is True,
       "plugins-runner: read_only, cap_drop [ALL] e init")
checar(sorted(run.get("cap_add") or []) == sorted(["SETUID", "SETGID", "CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL"]),
       "plugins-runner: cap_add do upstream, nem uma a mais")
lim = ((run.get("deploy") or {}).get("resources") or {}).get("limits") or {}
checar(bool(lim.get("memory")) and isinstance(lim.get("pids"), int), "plugins-runner: limits.memory e limits.pids")
tmp = [v for v in run.get("volumes") or [] if isinstance(v, dict) and v.get("type") == "tmpfs"]
checar([v.get("target") for v in tmp] == ["/tmp"], "plugins-runner: /tmp em tmpfs (raiz read_only)")
eg = svcs.get("plugins-egress") or {}
checar(sorted(eg.get("networks") or []) == ["default", "plugins"], "plugins-egress em default e plugins")
checar(eg.get("user") == "65534:65534" and eg.get("read_only") is True and eg.get("cap_drop") == ["ALL"],
       "plugins-egress: user 65534:65534, read_only e cap_drop [ALL]")

# 6. Runner e egress sem nada do backend.
PROIBIDAS = ("DATABASE_URL", "SECRET_KEY", "PLUGGY", "AGENTS_", "SMTP_", "REDIS_URL", "POSTGRES")
for nome in ("plugins-runner", "plugins-egress"):
    env = (svcs.get(nome) or {}).get("environment") or {}
    achadas = sorted(k for k in env if any(p in k for p in PROIBIDAS))
    checar(not achadas, f"{nome}: sem banco, SECRET_KEY nem credencial de provedor (achado: {achadas})")
    refs = sorted({r for v in env.values() for r in re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", str(v))}
                  - {"PLUGINS_RUNNER_TOKEN", "PLUGINS_EGRESS_SECRET"})
    checar(not refs, f"{nome}: nenhum valor referencia segredo do backend, com ou sem chaves (achado: {refs})")
    extra = sorted(k for k in ("env_file", "secrets") if k in (svcs.get(nome) or {}))
    checar(not extra, f"{nome}: sem env_file nem secrets (achado: {extra})")

# 7. migrate de execução única.
mig = (svcs.get("migrate") or {}).get("deploy") or {}
checar((mig.get("restart_policy") or {}).get("condition") == "on-failure", "migrate: restart_policy on-failure")
# Sem depends_on, a única ordem é o entrypoint: o app não sobe antes do schema em head.
for nome in ("backend", "celery-worker", "celery-beat", "mcp-server"):
    ep = " ".join((svcs.get(nome) or {}).get("entrypoint") or [])
    checar("alembic current --check-heads" in ep, f"{nome}: entrypoint com alembic current --check-heads")

# 8. Dados só em /srv/containers/securo/, serviço com volume preso ao manager.
SUBDIRS = {"secrets", "backups", "attachments", "agent_knowledge", "embedding_models", "plugins", "pgdata"}
vistos = set()
for nome, s in svcs.items():
    binds = []
    for v in s.get("volumes") or []:
        if isinstance(v, dict):
            if v.get("type") == "tmpfs":
                continue
            binds.append(str(v.get("source", "")))
        else:
            binds.append(str(v).split(":", 1)[0])
    for origem in binds:
        checar(origem.startswith("/srv/containers/securo/"), f"{nome}: volume {origem} em /srv/containers/securo/")
        vistos.add(origem.removeprefix("/srv/containers/securo/").strip("/"))
    if binds:
        rest = ((s.get("deploy") or {}).get("placement") or {}).get("constraints") or []
        checar("node.role == manager" in rest, f"{nome}: tem volume e está preso ao node.role == manager")
checar(vistos == SUBDIRS, f"subdiretórios de dados = os 7 que a Task 3 cria (achado: {sorted(vistos)})")
checar("volumes" not in compose, "nenhum volume nomeado no topo")
REDES = {"redis": ["default"], "db": ["default"], "frontend": ["default", "traefik_public"],
         "mcp-server": ["default", "plugins", "traefik_public"], "backend": ["default", "plugins"],
         "migrate": ["default", "plugins"], "celery-worker": ["default", "plugins"],
         "celery-beat": ["default", "plugins"], "plugins-runner": ["plugins"],
         "plugins-egress": ["default", "plugins"]}
for nome, esperado in REDES.items():
    achado = sorted((svcs.get(nome) or {}).get("networks") or [])
    checar(achado == esperado, f"{nome}: redes exatas {esperado} (achado: {achado})")
checar(set(svcs) == set(REDES), f"serviços = os 10 do desenho (achado: {sorted(set(svcs) ^ set(REDES))})")

# 9. Inventário: registro aberto desligado.
inv = yaml.safe_load(ler(RAIZ / "inventories/_common/all.yml", "inventories/_common/all.yml") or "{}") or {}
checar(inv.get("securo_registration_enabled") is False, "inventário: securo_registration_enabled: false")

# 10. Playbook 04: o stack_env preenche as 16 variáveis do compose, nem uma a mais.
pb04 = yaml.safe_load(ler(RAIZ / "playbooks/04-stack-management.yml", "playbooks/04-stack-management.yml") or "[]") or [{}]
item = next((t for t in pb04[0].get("tasks") or [] if (t.get("vars") or {}).get("stack_name") == "securo"), {})
vars_item = item.get("vars") or {}
env04 = {e.get("name"): str(e.get("value")) for e in vars_item.get("stack_env") or []}
checar(set(env04) == CONSUMIDAS, f"04: stack_env = as 16 do compose (sobra: {sorted(set(env04) - CONSUMIDAS)}, "
       f"falta: {sorted(CONSUMIDAS - set(env04))})")
checar(item.get("no_log") is True, "04: item do Securo com no_log: true")
checar(vars_item.get("stack_repo_ref") == "{{ securo_repo_ref }}", "04: stack_repo_ref = securo_repo_ref")
ESPERADO04 = {
    "FQDN": "{{ fqdn_securo }}", "FQDN_MCP": "{{ fqdn_securo_mcp }}",
    "POSTGRES_PASSWORD": "{{ securo_postgres_password }}", "SECRET_KEY": "{{ securo_secret_key }}",
    "AGENTS_MCP_JWT_SECRET": "{{ securo_agents_mcp_jwt_secret }}",
    "PLUGINS_RUNNER_TOKEN": "{{ securo_plugins_runner_token }}",
    "PLUGINS_EGRESS_SECRET": "{{ securo_plugins_egress_secret }}",
    "PLUGGY_CLIENT_ID": "{{ securo_pluggy_client_id }}", "PLUGGY_CLIENT_SECRET": "{{ securo_pluggy_client_secret }}",
    "SMTP_HOST": "{{ securo_smtp_host }}", "SMTP_PORT": "{{ securo_smtp_port | default(587, true) | string }}",
    "SMTP_USERNAME": "{{ securo_smtp_username }}", "SMTP_PASSWORD": "{{ securo_smtp_password }}",
    "EMAIL_FROM": "{{ securo_email_from }}",
    "REGISTRATION_ENABLED": "{{ securo_registration_enabled | string | lower }}",
    "OLLAMA_URL": "",  # sem IA no Securo (05/12/2026): só o MCP; o backend sobe sem Ollama
}
checar(set(ESPERADO04) == CONSUMIDAS, "gate: ESPERADO04 cobre as mesmas 16 variáveis do compose")
for nome, valor in sorted(ESPERADO04.items()):
    checar(env04.get(nome) == valor, f"04: {nome} recebe exatamente a variável do contrato")
req04 = set(((pb04[0].get("pre_tasks") or [{}])[0].get("vars") or {}).get("required_secrets") or [])
GERADAS = {"securo_secret_key", "securo_postgres_password", "securo_agents_mcp_jwt_secret",
           "securo_plugins_runner_token", "securo_plugins_egress_secret"}
checar(GERADAS <= req04, f"04: required_secrets inclui as 5 geradas do Securo (falta: {sorted(GERADAS - req04)})")

# 11. Playbook 01: subpastas que o Swarm exige antes do deploy, com o dono das imagens da fábrica.
pb01 = yaml.safe_load(ler(RAIZ / "playbooks/01-bootstrap-os.yml", "playbooks/01-bootstrap-os.yml") or "[]") or [{}]
tasks01 = pb01[0].get("tasks") or []


def arq(t):
    return t.get("ansible.builtin.file") or {}


pais = [t for t in tasks01 if "securo" in (t.get("loop") or []) and "{{ item }}" in str(arq(t).get("path"))]
checar(len(pais) == 1, "01: `securo` no loop de subpastas de serviços")
subs = [t for t in tasks01 if "/securo/{{ item.path }}" in str(arq(t).get("path"))]
checar(len(subs) == 1 and (arq(subs[0]).get("owner"), arq(subs[0]).get("group"), arq(subs[0]).get("mode"))
       == ("{{ item.owner }}", "{{ item.group }}", arq(pais[0]).get("mode") if pais else None),
       "01: subpastas do Securo (menos pgdata) em task própria, dono e grupo do item, modo do loop existente")
DONOS01 = {"secrets": ("{{ system_user }}", "docker"), "plugins": ("{{ system_user }}", "docker"),
           **{d: ("65534", "65534") for d in ("backups", "attachments", "agent_knowledge", "embedding_models")}}
achado01 = {i.get("path"): (i.get("owner"), i.get("group")) for i in (subs[0].get("loop") or [])} if subs else {}
checar(achado01 == DONOS01, f"01: dono das subpastas = o das imagens (65534; plugins do runner root) (achado: {achado01})")
pg = [t for t in tasks01 if str(arq(t).get("path")).endswith("/securo/pgdata")]
checar(len(pg) == 1 and arq(pg[0]).get("state") == "directory"
       and (arq(pg[0]).get("owner"), arq(pg[0]).get("group"), arq(pg[0]).get("mode")) == ("999", "999", "0700")
       and "recurse" not in arq(pg[0]),
       "01: pgdata 999:999 0700 (o postgres da fábrica roda como 999 e não faz chown)")

# 12. F6: imagens da fábrica sem root. O que muda junto com a troca de imagem.
from jinja2 import Environment as _Env  # noqa: E402

_jinja = _Env()
_jinja.filters["intersect"] = lambda a, b: [x for x in a if x in b]
_jinja.filters["difference"] = lambda a, b: [x for x in a if x not in b]
_jinja.filters["extract"] = lambda k, d: d[k]
_jinja.filters["from_yaml"] = yaml.safe_load
_jinja.filters["regex_replace"] = lambda v, a, b: re.sub(a, b, v)


def avaliar(expr, **ctx):
    return _jinja.compile_expression(str(expr).strip().removeprefix("{{").removesuffix("}}"))(**ctx)


# 12a. root só no plugins-runner, com o motivo no compose.
com_user = {n: str(s.get("user")) for n, s in svcs.items() if "user" in s}
checar(com_user == {"plugins-runner": "0:0", "plugins-egress": "65534:65534"},
       f"user: 0:0 só no plugins-runner (e o 65534 do egress) (achado: {com_user})")
linhas = texto.splitlines()
i_root = [i for i, ln in enumerate(linhas) if ln.strip() == 'user: "0:0"']
checar(len(i_root) == 1 and any("geteuid" in ln and ln.strip().startswith("#")
                                for ln in linhas[max(0, i_root[0] - 6):i_root[0]]),
       "compose: o user 0:0 do plugins-runner vem com o comentário do sandbox (geteuid)")
checar(all(s.get("cap_drop") == ["ALL"] for s in svcs.values()), "todo serviço com cap_drop [ALL]")
checar(all("security_opt" not in s for s in svcs.values()), "nenhum security_opt (o stack deploy descarta)")

# 12b. beat grava a agenda em /tmp (65534 não escreve em /app).
cmd_beat = (svcs.get("celery-beat") or {}).get("command") or []
i_sch = cmd_beat.index("--schedule") if "--schedule" in cmd_beat else -1
checar(i_sch >= 0 and i_sch + 1 < len(cmd_beat) and str(cmd_beat[i_sch + 1]).startswith("/tmp/"),
       f"celery-beat: --schedule em /tmp/ (achado: {cmd_beat})")

# 12c. healthcheck do redis que reprova MISCONF: o redis-cli sai 0 também no erro.
hc = ((svcs.get("redis") or {}).get("healthcheck") or {}).get("test") or []
checar(len(hc) == 2 and hc[0] == "CMD-SHELL" and "redis-cli SET " in hc[1] and "= OK" in hc[1]
       and "ping" not in hc[1].lower(),
       f"redis: healthcheck grava e compara com OK, não só ping (achado: {hc})")
checar("deploy" not in (svcs.get("redis") or {}),
       "redis: sem placement (o 04 faz o backup no nó da task; mover a task zera o /data)")

# 12d. 04: chown antes do deploy, recursivo e sem seguir link; segredos só pelo grupo.
play04 = pb04[0]
t04 = play04.get("tasks") or []
i_dep = next((i for i, t in enumerate(t04) if (t.get("vars") or {}).get("stack_name") == "securo"), len(t04))
antes = t04[:i_dep]


def blocos(tasks):
    for t in tasks:
        yield t
        yield from blocos(t.get("block") or [])


DONOS04 = {**{d: ("65534", "65534") for d in ("attachments", "backups", "agent_knowledge", "embedding_models")},
           "pgdata": ("999", "999")}
achado04 = {i.get("path"): (i.get("owner"), i.get("group")) for i in (play04.get("vars") or {}).get("securo_dados") or []}
checar(achado04 == DONOS04, f"04: securo_dados = 65534 nos 4 binds e 999 no pgdata (achado: {achado04})")
checar((play04.get("vars") or {}).get("securo_dir") == "/srv/containers/securo", "04: securo_dir = /srv/containers/securo")
rec = [arq(t) for t in antes if arq(t).get("recurse") is True and t.get("loop") == "{{ securo_dados }}"]
checar(len(rec) == 1 and (rec[0].get("path"), rec[0].get("owner"), rec[0].get("group"))
       == ("{{ securo_dir }}/{{ item.path }}", "{{ item.owner }}", "{{ item.group }}"),
       "04: chown recursivo de securo_dados antes do deploy, com path, owner e group do item")
checar(len(rec) == 1 and rec[0].get("follow") is False, "04: o chown recursivo não segue symlink (follow: false)")
# A 0.27 lê segredo de CREDENTIALS_DIRECTORY (padrão /run/secrets), não do bind
# em /app/secrets: o 04 não mexe em dono, grupo nem modo de secrets.
checar(not any("secrets" in str(arq(t).get("path")) or "secrets" in str((t.get("ansible.builtin.find") or {}).get("paths"))
               for t in blocos(t04)),
       "04: não mexe em secrets (ninguém lê o bind na 0.27)")
checar("CREDENTIALS_DIRECTORY" not in texto, "compose: sem CREDENTIALS_DIRECTORY (segredo vem do ambiente)")

# 12e. 04: backup antes do deploy e antes do chown, fail-closed, conferido.
def argv(t):
    return [str(a) for a in (t.get("ansible.builtin.command") or {}).get("argv") or []]


def shell(t):
    return str(t.get("ansible.builtin.shell") or "")


i_rec = next((i for i, t in enumerate(antes) if arq(t).get("recurse") is True), len(antes))
pre = list(blocos(antes[:i_rec]))
checar(not any("ignore_errors" in t or t.get("failed_when") is False for t in pre),
       "04: backup sem ignore_errors nem failed_when: false")
ls = next((t for t in pre if argv(t)[:3] == ["docker", "service", "ls"]), {})
checar("label=com.docker.stack.namespace=securo" in argv(ls) and ls.get("check_mode") is False,
       "04: lista os serviços da stack securo antes do backup")
reg_ls = ls.get("register") or "_sem_ls"


def bloco_de(marca):
    return next((t for t in antes[:i_rec] if t.get("block") and any(marca in shell(b) or marca in argv(b)
                                                                    for b in t["block"])), {})


for marca, svc in (("pg_dump", "securo_db"), ("SAVE", "securo_redis")):
    if svc == "securo_redis":
        b = bloco_de(marca)
        when = b.get("when") or []
        ctx = lambda no_ar, check=False: all(avaliar(c, ansible_check_mode=check, **{reg_ls: {"stdout_lines": no_ar}})
                                             for c in (when if isinstance(when, list) else [when]))
        checar(bool(b) and ctx([svc]) is True and ctx([]) is False and ctx([svc], check=True) is False,
               f"04: backup de {svc} roda com ele no ar e pula na primeira instalação e em --check")
        continue
    b = bloco_de(marca)
    when = b.get("when") or []
    ctx = lambda no_ar, check=False: all(avaliar(c, ansible_check_mode=check, **{reg_ls: {"stdout_lines": no_ar}})
                                         for c in (when if isinstance(when, list) else [when]))
    checar(bool(b) and ctx([svc]) is True and ctx([]) is False and ctx([svc], check=True) is False,
           f"04: backup de {svc} roda com ele no ar e pula na primeira instalação e em --check")
    cid = [t for t in b.get("block") or [] if argv(t)[:2] == ["docker", "ps"]]
    checar(len(cid) == 1 and f"label=com.docker.swarm.service.name={svc}" in argv(cid[0])
           and "status=running" in argv(cid[0]), f"04: acha o container em execução de {svc}")
    reg_cid = cid[0].get("register") if cid else "_sem_cid"
    um = next((t["ansible.builtin.assert"]["that"] for t in b.get("block") or []
               if reg_cid in str((t.get("ansible.builtin.assert") or {}).get("that"))), None)
    checar(um is not None and all(avaliar(c, **{reg_cid: {"stdout_lines": ["a"]}}) for c in um)
           and not all(avaliar(c, **{reg_cid: {"stdout_lines": []}}) for c in um)
           and not all(avaliar(c, **{reg_cid: {"stdout_lines": ["a", "b"]}}) for c in um),
           f"04: exige exatamente um container de {svc} (zero ou dois para o play)")
pg_b = bloco_de("pg_dump").get("block") or []
dump = next((shell(t) for t in pg_b if "pg_dump" in shell(t)), "")
checar("-Fc" in dump and "{{ securo_db_user" in dump and "{{ securo_db_name" in dump
       and "securo_backup_dir ~ '/securo.dump'" in dump and "umask 077" in dump,
       "04: pg_dump -Fc com usuário e banco do compose, para _backup/<ts>/securo.dump, umask 077")
db_env = (svcs.get("db") or {}).get("environment") or {}
checar(((play04.get("vars") or {}).get("securo_db_user"), (play04.get("vars") or {}).get("securo_db_name"))
       == (db_env.get("POSTGRES_USER"), db_env.get("POSTGRES_DB")),
       "04: securo_db_user/securo_db_name = POSTGRES_USER/POSTGRES_DB do compose")
tam = next((t for t in pg_b if "stat.size > 0" in str((t.get("ansible.builtin.assert") or {}).get("that"))), None)
checar(tam is not None, "04: exige dump não vazio")
lista = next((shell(t) for t in pg_b if "pg_restore --list" in shell(t)), "")
checar("securo_backup_dir ~ '/securo.dump'" in lista and "<" in lista,
       "04: pg_restore --list contra o arquivo gravado")
rd_b = bloco_de("SAVE").get("block") or []
save = next((t for t in rd_b if argv(t)[-2:] == ["redis-cli", "SAVE"]), {})
reg_save = save.get("register") or "_sem_save"
fw = save.get("failed_when")
checar(fw is not None and avaliar(fw, **{reg_save: {"rc": 0, "stdout": "OK"}}) is False
       and avaliar(fw, **{reg_save: {"rc": 0, "stdout": "ERR"}}) is True,
       "04: SAVE do redis falha sem OK")
cp = next((t for t in rd_b if argv(t)[:2] == ["docker", "cp"]), {})
checar(argv(cp)[-1:] == ["{{ securo_backup_dir }}/redis-dump.rdb"], "04: copia o dump.rdb para _backup/<ts>/")
sha = next((t["ansible.builtin.assert"]["that"] for t in rd_b
            if "sha" in str((t.get("ansible.builtin.assert") or {}).get("that"))
            or "rdb" in str((t.get("ansible.builtin.assert") or {}).get("that"))), None)
regs_sha = [t.get("register") for t in rd_b if "sha256sum" in argv(t)]
if sha and len(regs_sha) == 2:
    h1, h2 = "a" * 64, "b" * 64
    igual = all(avaliar(c, **{regs_sha[0]: {"stdout": f"{h1}  /data/dump.rdb"}, regs_sha[1]: {"stdout": f"{h1}  x"}}) for c in sha)
    dif = all(avaliar(c, **{regs_sha[0]: {"stdout": f"{h1}  /data/dump.rdb"}, regs_sha[1]: {"stdout": f"{h2}  x"}}) for c in sha)
else:
    igual, dif = None, None
checar(igual is True and dif is False, "04: sha256 da cópia do dump.rdb conferido com o da origem")
bk = [arq(t) for t in pre if "{{ securo_dir }}/_backup" in (t.get("loop") or [])]
checar(len(bk) == 2 and all((b.get("owner"), b.get("group"), b.get("mode")) == ("root", "root", "0700") for b in bk),
       "04: _backup/ só root, 0700 (no manager e no nó do redis)")
checar(any("now(" in str((t.get("ansible.builtin.set_fact") or {}).get("securo_backup_dir")) for t in pre),
       "04: securo_backup_dir fixado uma vez (set_fact), não variável preguiçosa")

# 12f. 04: ALTER EXTENSION depois do deploy, no db novo, idempotente.
pos = t04[i_dep + 1:]
alter = next((t for t in pos if any("ALTER EXTENSION vector UPDATE" in a for a in argv(t))), {})
checar(bool(alter) and "pg_extension" in " ".join(argv(alter)) and "ON_ERROR_STOP=1" in argv(alter),
       "04: ALTER EXTENSION vector UPDATE depois do deploy, só com a extensão presente")
espera = next((t for t in (pos[:pos.index(alter)] if alter else []) if "until" in t and argv(t)[:2] == ["docker", "ps"]), {})
checar("services.db.image" in str(espera.get("until")), "04: o ALTER espera o container do db com a imagem nova")

# 12g. 04: backup do redis no nó onde a task roda (delegate_to), sem mover a task.
def task_de(lista, inicio):
    return next((t for t in lista if argv(t)[:len(inicio)] == inicio), {})


t_ps = task_de(rd_b, ["docker", "service", "ps"])
checar("desired-state=running" in argv(t_ps) and argv(t_ps)[-1:] == ["securo_redis"],
       "04: lista a task do redis que deve estar rodando (docker service ps)")
reg_tps = t_ps.get("register") or "_sem_tps"
um_t = next((t["ansible.builtin.assert"]["that"] for t in rd_b
             if reg_tps in str((t.get("ansible.builtin.assert") or {}).get("that"))), None)
checar(um_t is not None and all(avaliar(c, **{reg_tps: {"stdout_lines": ["a"]}}) for c in um_t)
       and not all(avaliar(c, **{reg_tps: {"stdout_lines": []}}) for c in um_t)
       and not all(avaliar(c, **{reg_tps: {"stdout_lines": ["a", "b"]}}) for c in um_t),
       "04: exige exatamente uma task do redis (zero ou duas para o play)")
reg_ti = task_de(rd_b, ["docker", "inspect"]).get("register") or "_sem_ti"
reg_na = task_de(rd_b, ["docker", "node", "inspect"]).get("register") or "_sem_na"
reg_si = task_de(rd_b, ["docker", "info"]).get("register") or "_sem_si"
sf = next(((t["ansible.builtin.set_fact"]) for t in rd_b if t.get("ansible.builtin.set_fact")), {})
nome_nos, expr_nos = next(iter(sf.items()), ("_sem_nos", "[]"))
HV = {"node1": {"inventory_hostname": "node1", "ansible_host": "192.0.2.1"},
      "node2": {"inventory_hostname": "node2", "ansible_host": "192.0.2.2"}}


def nos(task, self_id, addr):
    try:
        return avaliar(expr_nos, hostvars=HV, groups={"homelab": ["node1", "node2"]}, inventory_hostname="node1",
                       **{reg_ti: {"stdout": task}, reg_si: {"stdout": self_id}, reg_na: {"stdout": addr}})
    except Exception as e:  # noqa: BLE001
        return f"erro: {e}"


casos = (nos("running N1 c1", "N1\n", "0.0.0.0\n"), nos("running N2 c2", "N1\n", "192.0.2.2\n"),
         nos("running N3 c3", "N1\n", "192.0.2.9\n"))
checar(casos == (["node1"], ["node2"], []),
       f"04: nó da task do redis = este (pelo id) ou o host do inventário com o ansible_host do Swarm (achado: {casos})")
ok_no = next((t["ansible.builtin.assert"]["that"] for t in rd_b
              if nome_nos in str((t.get("ansible.builtin.assert") or {}).get("that"))), None)


def no_ok(task, achados):
    return ok_no is not None and all(avaliar(c, **{reg_ti: {"stdout": task}, nome_nos: achados}) for c in ok_no)


checar(no_ok("running N2 c2", ["node2"]) and not no_ok("pending N2 c2", ["node2"])
       and not no_ok("running N2 c2", []) and not no_ok("running N2 c2", ["node1", "node2"]),
       "04: exige a task do redis running e um host único no inventário")
no_redis = [t for t in rd_b if argv(t)[:2] in (["docker", "exec"], ["docker", "cp"]) or argv(t)[:1] == ["sha256sum"]
            or arq(t)]
checar(len(no_redis) == 5 and all(t.get("delegate_to") == "{{ " + nome_nos + " | first }}" for t in no_redis),
       "04: diretório, SAVE, sha256 e cópia do redis rodam no nó da task (delegate_to)")
checar(all(f"{reg_ti}.stdout.split()[2]" in argv(t)[2] for t in no_redis if argv(t)[:2] in (["docker", "exec"], ["docker", "cp"])),
       "04: SAVE, sha256 e cópia usam o container da task inspecionada")
checar("constraint-add" not in ler(RAIZ / "playbooks/04-stack-management.yml", "04"),
       "04: nada manda mover a task do redis (recriar zera o /data)")

# 12h. 04: pgdata com banco e db fora do ar para o play (stack parada/removida).
st = next((t for t in pre if (t.get("ansible.builtin.stat") or {}).get("path") == "{{ securo_dir }}/pgdata/PG_VERSION"), {})
reg_st = st.get("register") or "_sem_st"
pgv = next((t["ansible.builtin.assert"]["that"] for t in pre
            if reg_st in str((t.get("ansible.builtin.assert") or {}).get("that"))), None)


def pgv_ok(no_ar, existe):
    return pgv is not None and all(avaliar(c, **{reg_ls: {"stdout_lines": no_ar}, reg_st: {"stat": {"exists": existe}}})
                                   for c in pgv)


checar(bool(st) and pgv_ok(["securo_db"], True) and not pgv_ok([], True) and pgv_ok([], False),
       "04: db fora do ar com PG_VERSION para o play; no ar, ou sem PG_VERSION (1ª instalação), segue")
checar(bool(st) and pre.index(st) < pre.index(bloco_de("pg_dump")) if st and bloco_de("pg_dump") in pre else False,
       "04: a checagem do PG_VERSION vem antes do backup")

# 12i. 04: chown dos binds 65534 de novo, depois que backend e celery-worker só têm a imagem nova.
esp_app = next((t for t in pos if argv(t)[:2] == ["docker", "ps"] and "securo_{{ item }}" in " ".join(argv(t))), {})
checar(esp_app.get("loop") == ["backend", "celery-worker"], "04: espera backend e celery-worker depois do deploy")
reg_app = esp_app.get("register") or "_sem_app"
crm = yaml.safe_dump({"services": {"backend": {"image": "r/securo-backend:0.27.0@sha256:" + "0" * 64}}})


def app_ok(linhas):
    # Como a tasks/portainer_stack.yml entrega: o stdout traz o SHA na 1ª linha; o compose vai em _compose_verificado.
    return avaliar(esp_app.get("until") or "False", item="backend", _compose_verificado=crm,
                   _compose_remoto={"stdout": "f" * 40 + "\n" + crm}, **{reg_app: {"stdout_lines": linhas}})


checar(bool(esp_app) and app_ok(["r/securo-backend:0.27.0"]) is True
       and app_ok(["r/securo-backend:0.27.0", "r/securo-backend:0.23.0"]) is False and app_ok([]) is False,
       "04: a espera só termina sem container da imagem antiga (e com algum da nova)")
rec2 = [t for t in (pos[pos.index(esp_app) + 1:] if esp_app else []) if arq(t).get("recurse") is True]
lp = avaliar(rec2[0].get("loop"), securo_dados=(play04.get("vars") or {}).get("securo_dados") or []) if rec2 else []
checar(len(rec2) == 1 and arq(rec2[0]).get("follow") is False
       and (arq(rec2[0]).get("path"), arq(rec2[0]).get("owner"), arq(rec2[0]).get("group"))
       == ("{{ securo_dir }}/{{ item.path }}", "{{ item.owner }}", "{{ item.group }}")
       and sorted(i["path"] for i in lp) == ["agent_knowledge", "attachments", "backups", "embedding_models"],
       f"04: chown recursivo (follow: false) dos 4 binds 65534 depois da espera (achado: {lp})")

checar("_compose_remoto" not in ler(RAIZ / "playbooks/04-stack-management.yml", "04"),
       "04: lê o compose de _compose_verificado (o stdout de _compose_remoto começa pelo SHA)")

if falhas:
    print(f"\n{len(falhas)} falha(s)")
    sys.exit(1)
print("\ngate do Securo OK")
