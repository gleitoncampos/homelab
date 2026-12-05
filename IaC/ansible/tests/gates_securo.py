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

# 1. Imagens com tag fixa.
BACKEND = "ghcr.io/securo-finance/securo-backend:0.23.0"
IMAGENS = {"frontend": "ghcr.io/securo-finance/securo-frontend:0.23.0",
           "db": "docker.io/pgvector/pgvector:0.8.1-pg16",
           "redis": "docker.io/library/redis:8.4.0-alpine"}
for nome in ESPERADOS:
    img = (svcs.get(nome) or {}).get("image")
    checar(img == IMAGENS.get(nome, BACKEND), f"{nome}: imagem {IMAGENS.get(nome, BACKEND)} (achado: {img})")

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
    "OLLAMA_URL": "{{ ('http://' ~ hostvars[groups['gpu'][0]].ansible_host ~ ':11434') "
                  "if (groups['gpu'] | default([]) | length > 0) else '' }}",
}
checar(set(ESPERADO04) == CONSUMIDAS, "gate: ESPERADO04 cobre as mesmas 16 variáveis do compose")
for nome, valor in sorted(ESPERADO04.items()):
    checar(env04.get(nome) == valor, f"04: {nome} recebe exatamente a variável do contrato")
req04 = set(((pb04[0].get("pre_tasks") or [{}])[0].get("vars") or {}).get("required_secrets") or [])
GERADAS = {"securo_secret_key", "securo_postgres_password", "securo_agents_mcp_jwt_secret",
           "securo_plugins_runner_token", "securo_plugins_egress_secret"}
checar(GERADAS <= req04, f"04: required_secrets inclui as 5 geradas do Securo (falta: {sorted(GERADAS - req04)})")

# 11. Playbook 01: subpastas que o Swarm exige antes do deploy; pgdata sem dono/modo impostos.
pb01 = yaml.safe_load(ler(RAIZ / "playbooks/01-bootstrap-os.yml", "playbooks/01-bootstrap-os.yml") or "[]") or [{}]
tasks01 = pb01[0].get("tasks") or []


def arq(t):
    return t.get("ansible.builtin.file") or {}


pais = [t for t in tasks01 if "securo" in (t.get("loop") or []) and "{{ item }}" in str(arq(t).get("path"))]
checar(len(pais) == 1, "01: `securo` no loop de subpastas de serviços")
subs = [t for t in tasks01 if "/securo/{{ item }}" in str(arq(t).get("path"))]
checar(len(subs) == 1 and sorted(subs[0].get("loop") or []) == sorted(SUBDIRS - {"pgdata"}),
       "01: subpastas do Securo (menos pgdata) criadas em task própria")
perm = lambda t: {k: arq(t).get(k) for k in ("owner", "group", "mode")}
checar(len(subs) == 1 and len(pais) == 1 and perm(subs[0]) == perm(pais[0]) and all(perm(pais[0]).values()),
       f"01: subpastas do Securo com o mesmo dono, grupo e modo do loop existente "
       f"(achado: {perm(subs[0]) if subs else None} contra {perm(pais[0]) if pais else None})")
pg = [t for t in tasks01 if str(arq(t).get("path")).endswith("/securo/pgdata")]
checar(len(pg) == 1 and arq(pg[0]).get("state") == "directory"
       and not any(k in arq(pg[0]) for k in ("owner", "group", "mode", "recurse")),
       "01: pgdata criada sem impor dono nem modo (o entrypoint do postgres faz chown)")

if falhas:
    print(f"\n{len(falhas)} falha(s)")
    sys.exit(1)
print("\ngate do Securo OK")
