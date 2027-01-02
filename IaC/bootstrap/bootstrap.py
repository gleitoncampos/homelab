#!/usr/bin/env python3
"""
bootstrap.py — gera os pré-requisitos que o Ansible e o Terraform consomem.

NÃO substitui nenhum dos dois. Ele produz as *entradas* — vault, inventário,
tfvars, chave SSH — e para aí. O `bootstrap.sh` anterior deste repositório foi
deletado por duplicar o `01-bootstrap-os.yml`; a lição está registrada no
CLAUDE.md e vale aqui: se este script começar a instalar pacote ou configurar
host, a duplicação volta.

O desenho central é uma FONTE ÚNICA. O mesmo valor era pedido em vários lugares:
o gateway vivia em três arquivos (`swarm_gateway` no Terraform, `mgmt_gateway_ip`
no inventário, e o plano de VLANs), e a chave SSH pública em dois. Cada duplicata
é uma chance de divergência silenciosa. Aqui as respostas ficam num arquivo só e
se espalham para os alvos.

Consequência prática: rodar de novo NÃO repergunta nada. Regenera a partir do
arquivo de respostas, o que torna a operação idempotente por construção. Para
corrigir um IP, edite uma linha e rode de novo.

    make bootstrap              # primeira vez: pergunta e gera
    make bootstrap              # depois: regenera a partir das respostas
    make bootstrap ARGS=--dry-run
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import tempfile
from datetime import date
from hashlib import sha256
from pathlib import Path

# ---------------------------------------------------------------------------
# Caminhos
# ---------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
IAC = HERE.parent
REPO = IAC.parent
ANSIBLE = IAC / "ansible"
TERRAFORM = IAC / "terraform" / "proxmox"

ANSWERS = IAC / "homelab.local.yml"
ANSWERS_TEMPLATE = HERE / "templates" / "answers.yml.tmpl"
CREDENTIALS = HERE / "CREDENCIAIS.local.txt"
VAULT_PASS = ANSIBLE / ".ansible_vault_pass"
# Fora do repositório, na pasta de chaves do usuário: chave privada não é
# artefato do projeto, e dentro dele dependia de uma linha do .gitignore.
SSH_KEY = Path.home() / ".ssh" / "homelab_ed25519"
# Hash de cada saída de configuração na última geração: é o que distingue
# arquivo que o bootstrap pode regenerar de arquivo editado à mão.
STATE = IAC / ".bootstrap-state.local.json"

ENVS = ("prod", "dev")

# ---------------------------------------------------------------------------
# Saída
# ---------------------------------------------------------------------------
TTY = sys.stdout.isatty()


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if TTY else text


def step(msg: str) -> None:
    print(_c("1", f"\n{msg}"))


def ok(msg: str) -> None:
    print(f"  {_c('32', '✓')} {msg}")


def warn(msg: str) -> None:
    print(f"  {_c('33', '!')} {msg}")


def info(msg: str) -> None:
    print(f"  {_c('90', '–')} {msg}")


def die(msg: str, *, hint: str = "") -> None:
    print(f"\n  {_c('31', '✗')} {msg}", file=sys.stderr)
    if hint:
        print(f"      {hint}", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
# Catálogo de segredos
# ---------------------------------------------------------------------------
# `humano` marca o segredo que VOCÊ precisa conhecer para conseguir logar. Esses
# vão para o arquivo de credenciais; os demais nunca são exibidos, porque quem
# os lê é o Ansible.
#
# (chave, gerador, humano, descrição)
GENERATED = [
    ("portainer_admin_password", "senha", True, "Portainer — admin do cluster"),
    ("grafana_admin_password", "senha", True, "Grafana — admin"),
    ("paperless_postgres_password", "senha", False, ""),
    ("galeria_db_password", "senha", False, ""),
    # Administradores do paperless e da galeria, criados pelo 04. Ficam só no
    # vault (decisão do dono): não vão para o arquivo de credenciais.
    ("paperless_admin_password", "senha", False, ""),
    ("galeria_admin_password", "senha", False, ""),
    ("postgres_vikunja_password", "senha", False, ""),
    ("postgres_linkwarden_password", "senha", False, ""),
    ("paperless_secret_key", "hex", False, ""),
    ("cronicle_secret_key", "hex", False, ""),
    ("bytestash_jwt_secret", "hex", False, ""),
    # Segredo compartilhado entre o Portainer e os agentes do Swarm
    # (AGENT_SECRET). Faltava: o 02-bootstrap-cluster abortava no gate do
    # vault (13/10/2026).
    ("portainer_agent_secret", "hex", False, ""),
    ("wifi_main_password", "wifi", True, "Wi-Fi principal"),
    ("wifi_iot_password", "wifi", True, "Wi-Fi IoT"),
    ("wifi_media_password", "wifi", True, "Wi-Fi mídia"),
    ("wifi_guest_password", "wifi", True, "Wi-Fi visitantes"),
    # Senha do usuário SMB que o Proxmox usa para montar o share de backup do
    # NAS. Humana porque quem a cadastra do outro lado é você, na interface do
    # OMV: sem ela, o storage aparece na UI do Proxmox e nunca monta — e o
    # vzdump falha toda noite contra um destino inativo.
    ("proxmox_backup_share_password", "senha", True, "NAS — usuário SMB do backup"),
    # Segundo administrador do NAS, além do `admin` que o OMV cria. Humana pelo
    # mesmo motivo da anterior: é com ela que uma pessoa entra na interface do
    # OMV. A conta vive no config.xml, que a recriação da VM destrói — sem esta
    # chave, uma reconstrução devolve o NAS com um administrador a menos.
    ("omv_admin_password", "senha", True, "NAS — segundo administrador"),
    # Usuário SMB `homelab-local`, dono único do share do CT do Orca (state do
    # Terraform e arquivos locais). Gerada, não humana: só máquina a usa (o
    # 00-omv-setup.yml cria o usuário com ela e o 09-orca-host.yml a grava na
    # credencial do CIFS).
    ("homelab_local_smb_password", "senha", False, ""),
    # Usuário SMB `scf-agenda` do OMV, dono do share gdrive (Drive montado pelo
    # rclone no NAS); o 13-scf-agenda.yml monta o share com ela no nó do CT.
    ("scf_agenda_smb_password", "senha", False, ""),
    # Usuários SMB dos shares `paperless`, `galeria` e `triagem` (este só
    # leitura). Mesmo molde: o 00-omv-setup.yml cria os usuários com elas e o
    # host que monta o share as grava na credencial do CIFS.
    ("paperless_smb_password", "senha", False, ""),
    ("galeria_smb_password", "senha", False, ""),
    ("vision_midia_smb_password", "senha", False, ""),
    # Usuário SMB `darkhold`, dono único do share do cofre do Obsidian.
    ("darkhold_smb_password", "senha", False, ""),
    # Syncthing do cofre: chave da API (04 e resumo da agenda) e senha da GUI,
    # que é você quem digita.
    ("syncthing_darkhold_api_key", "token", False, ""),
    ("syncthing_darkhold_gui_password", "senha", True, "Syncthing do cofre — GUI"),
    ("triagem_ro_smb_password", "senha", False, ""),
    # Dois usuários do NUT, duas senhas. Separar não é zelo: o usuário
    # `upsmon` primary pode declarar FSD e derrubar o parque inteiro, e o
    # secondary só obedece. Não há terceira para o exportador do Prometheus —
    # o upsd não pede credencial para ler variável.
    ("nut_monitor_password", "senha", False, ""),
    ("nut_secondary_password", "senha", False, ""),
    # Exporter do Proxmox: usuário prometheus@pve, só PVEAuditor, criado nos
    # dois hosts pelo 00-proxmox-api-token.yml com ESTA senha. Senha e não
    # token: os dois hipervisores não são cluster, e token tem valor diferente por
    # host — o exporter usa uma credencial só para os dois (13/10/2026).
    ("pve_exporter_password", "senha", False, ""),
    # ntfy: três usuários, uma senha cada. `alertmanager` e `nut` (upssched) só
    # ESCREVEM nos tópicos; `celular` só LÊ. Humana só a do celular: é digitada
    # no app do ntfy. Os hashes bcrypt que o servidor lê saem em render_vault.
    ("ntfy_alertmanager_password", "senha", False, ""),
    ("ntfy_celular_password", "senha", True, "ntfy, o celular"),
    ("ntfy_nut_password", "senha", False, ""),
    # Securo: todos hex, de máquina. A senha do Postgres vai dentro da
    # DATABASE_URL: base64 com `/` ou `+` quebraria a URL.
    ("securo_secret_key", "hex", False, ""),
    ("securo_postgres_password", "hex", False, ""),
    ("securo_agents_mcp_jwt_secret", "hex", False, ""),
    ("securo_plugins_runner_token", "hex", False, ""),
    ("securo_plugins_egress_secret", "hex", False, ""),
    # Segredo de sessão do Webapp do Hermes: fixo (sem ele a sessão cai a cada
    # restart do serviço).
    ("hermes_webapp_segredo", "hex", False, ""),
    # Stack de mídia (14-midia.yml): usuário SMB `midia`, dono do share midia
    # (o 00-omv-setup.yml cria, o nó do CT monta), e as API keys dos arrs,
    # fixadas por variável de ambiente para o Recyclarr e o Cleanuparr as
    # lerem do vault (o 14 usa os 32 primeiros caracteres, formato dos arrs).
    ("midia_smb_password", "senha", False, ""),
    ("midia_sonarr_api_key", "hex", False, ""),
    ("midia_radarr_api_key", "hex", False, ""),
    ("midia_lidarr_api_key", "hex", False, ""),
    ("midia_prowlarr_api_key", "hex", False, ""),
    # Senha do x11vnc da stack vision (sidecar muse4ai-vnc, 14-stack-vision.yml).
    # Humana: é digitada no cliente VNC. O protocolo VNC só usa os 8 primeiros
    # caracteres.
    ("vision_muse_vnc_senha", "senha", True, "Muse4AI — VNC (só os 8 primeiros caracteres contam)"),
]

# Impossíveis de gerar: vêm do console de um terceiro. O valor está em imprimir
# a URL exata, porque procurar onde se obtém cada uma é o que consome tempo.
EXTERNAL = [
    (
        "cloudflare_email",
        "E-mail da conta Cloudflare",
        "https://dash.cloudflare.com/",
        "",
    ),
    (
        "cloudflare_api_token",
        "Token de API da Cloudflare",
        "https://dash.cloudflare.com/profile/api-tokens",
        "Escopo: Zone:DNS:Edit + Zone:Zone:Read, restrito à sua zona",
    ),
    (
        "opnsense_pppoe_username",
        "Usuário PPPoE do provedor",
        "",
        "Conta do PROVEDOR, não do lab — rotacionar exige contato com ele",
    ),
    (
        "geoip_license_key",
        "Chave GeoLite2 (opcional, vazio desativa)",
        "https://www.maxmind.com/en/accounts/current/license-key",
        "",
    ),
    (
        # Opcional por desenho: vazio, o partial do Tailscale grava
        # <preAuthKey/> e a autenticação é feita pela GUI. Mas a variável tem
        # de EXISTIR — o `{% if %}` do template aborta com "is undefined".
        "opnsense_tailscale_preauth_key",
        "Chave de pré-autorização do Tailscale (opcional, vazio = autentica pela GUI)",
        "https://login.tailscale.com/admin/settings/keys",
        "Chave viva no vault é credencial de admissão: prefira vazio + GUI",
    ),
    (
        "opnsense_etpro_telemetry_token",
        "Token ETPro (opcional, vazio desativa)",
        "https://www.proofpoint.com/us/products/et-pro-ruleset",
        "⚠️ O valor anterior esteve em 25 commits: gere um NOVO, não reaproveite",
    ),
    # Securo: as quatro são opcionais (vazio desativa a integração).
    (
        "securo_pluggy_client_id",
        "Pluggy client ID do Securo (opcional, vazio desativa)",
        "https://meu.pluggy.ai/",
        "Meu Pluggy: Development Application",
    ),
    (
        "securo_pluggy_client_secret",
        "Pluggy client secret do Securo (opcional, vazio desativa)",
        "https://meu.pluggy.ai/",
        "Meu Pluggy: Development Application",
    ),
    (
        "securo_smtp_username",
        "Usuário SMTP do Securo (opcional, vazio desativa o e-mail)",
        "",
        "",
    ),
    (
        "securo_smtp_password",
        "Senha SMTP do Securo (opcional, vazio desativa o e-mail)",
        "",
        "",
    ),
    # Hermes: sem eles o 10-hermes-host.yml aborta no gate do vault.
    (
        "hermes_api_key",
        "Chave do OpenRouter para o Hermes (vazio se não usar o Hermes)",
        "https://openrouter.ai/settings/keys",
        "",
    ),
    (
        "hermes_webapp_senha_hash",
        "Hash scrypt da senha do Webapp do Hermes (vazio se não usar o Hermes)",
        "",
        "Cole o HASH, nunca a senha: comando em group_vars/hermes/10-defaults.yml",
    ),
    # Stack de mídia: sem ela o 14-midia.yml aborta no gate do vault.
    (
        "midia_protonvpn_wireguard_key",
        "Chave privada WireGuard do ProtonVPN para o Gluetun (vazio se não usar a stack de mídia)",
        "https://account.protonvpn.com/downloads",
        "Configuração WireGuard com NAT-PMP (port forwarding) ligado; só a PrivateKey",
    ),
]

# Senha que uma PESSOA digita é perguntada, com sugestão: Enter aceita a
# sugestão, ou digita-se outra. A sugestão usa o alfabeto do Wi-Fi (sem
# ambiguidade visual, sem símbolo): a base64 de antes não passava pelo teclado
# ABNT da console do noVNC, e a senha do admin do OPNsense ficou impossível de
# digitar lá em 12/10/2026. Limites: os do validate_vault.yml (Portainer e
# Grafana >= 16) e os do WPA2 (8 a 63).
LIMITES_SENHA = {
    "portainer_admin_password": (16, None),
    "grafana_admin_password": (16, None),
    # Contas de administrador: mínimo de 12 (proposta de 12/10/2026, aceita em
    # 14/10 — a senha do admin do OPNsense tinha saído igual ao usuário).
    "omv_admin_password": (12, None),
    "proxmox_backup_share_password": (12, None),
    "ntfy_alertmanager_password": (16, None),
    "ntfy_celular_password": (16, None),
    "ntfy_nut_password": (16, None),
    "wifi_main_password": (8, 63),
    "wifi_iot_password": (8, 63),
    "wifi_media_password": (8, 63),
    "wifi_guest_password": (8, 63),
}

# Mínimo das senhas de administrador que não estão em LIMITES_SENHA (admin e
# root do OPNsense, perguntados em segredos_opnsense).
MINIMO_ADMIN = 12

# Valores por ambiente: render_vault gera senha própria de dev para os que são
# senha. O token da Cloudflare só segue o vault de cada ambiente; o bootstrap
# não o separa sozinho.
POR_AMBIENTE = {
    "cloudflare_api_token",
    "paperless_postgres_password",
    "galeria_db_password",
    "paperless_admin_password",
    "galeria_admin_password",
    "postgres_vikunja_password",
    "postgres_linkwarden_password",
    "portainer_admin_password",
    "grafana_admin_password",
    "ntfy_alertmanager_password",
    "ntfy_celular_password",
    "ntfy_nut_password",
    "securo_secret_key",
    "securo_postgres_password",
    "securo_agents_mcp_jwt_secret",
    "securo_plugins_runner_token",
    "securo_plugins_egress_secret",
    "syncthing_darkhold_api_key",
    "syncthing_darkhold_gui_password",
}

# Senha recusada em QUALQUER pergunta, além do nome de usuário da conta:
# nomes de conta e padrões de fábrica que um ataque tenta primeiro.
SENHAS_PROIBIDAS = ("admin", "root", "opnsense", "password", "senha")

# Nome de cada rede Wi-Fi, perguntado como as senhas. O padrão vem do arquivo
# de respostas. Os quatro nomes de EXEMPLO são recusados: o validate_vault.yml
# os barra (reescreveriam os SSID da casa com nomes publicados no repositório),
# e a lista espelha `vault_example_ssids` de lá.
WIFI_SSIDS = [
    ("wifi_main_ssid", "main", "Nome do Wi-Fi principal"),
    ("wifi_iot_ssid", "iot", "Nome do Wi-Fi IoT"),
    ("wifi_media_ssid", "media", "Nome do Wi-Fi mídia"),
    ("wifi_guest_ssid", "guest", "Nome do Wi-Fi visitantes"),
]
SSID_EXEMPLO = {"homelab-main", "homelab-iot", "homelab-media", "homelab-guest"}

# Os seis que o 01-opnsense-setup.yml exige (validate_vault). Até 12/10/2026
# ficavam vazios "porque bcrypt não sai da stdlib" — mas sai do módulo `bcrypt`
# ou do `mkpasswd` (pacote whois), e os vazios obrigavam a um `ansible-vault
# edit` à mão. Agora: admin com senha gerada; root com a senha que você definiu
# na instalação (perguntada); chave do admin = a chave SSH do bootstrap;
# certificado da GUI autoassinado; senha PPPoE perguntada.
OPNSENSE_SEGREDOS = [
    "opnsense_root_password_hash",
    "opnsense_admin_password_hash",
    "opnsense_admin_authorizedkeys_b64",
    "opnsense_pppoe_password_b64",
    "opnsense_gui_cert_crt_b64",
    "opnsense_gui_cert_key_b64",
]


# ---------------------------------------------------------------------------
# Geradores
# ---------------------------------------------------------------------------
def gen(kind: str) -> str:
    if kind == "senha":
        # base64 de 32 bytes: ~43 caracteres. Bem acima do mínimo de 16 que o
        # vault.yml.example exige para Portainer e Grafana.
        return base64.b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    if kind == "hex":
        return secrets.token_hex(32)
    if kind == "token":
        return secrets.token_urlsafe(24)
    if kind == "wifi":
        # WPA2 aceita até 63 caracteres, mas senha de Wi-Fi é digitada à mão em
        # TV, câmera e lâmpada. Alfabeto sem ambiguidade visual e comprimento
        # que ainda dá 24 caracteres — o problema real é digitação, não força.
        alfabeto = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        return "".join(secrets.choice(alfabeto) for _ in range(24))
    raise ValueError(kind)


def bcrypt_hash(senha: str) -> str:
    """bcrypt pelo módulo `bcrypt`, senão pelo `mkpasswd` — senha sempre pelo
    stdin, nunca por argumento (apareceria no `ps`)."""
    try:
        import bcrypt

        h = bcrypt.hashpw(senha.encode(), bcrypt.gensalt()).decode()
    except ImportError:
        mk = shutil.which("mkpasswd")
        if not mk:
            die("sem bcrypt para os hashes do OPNsense",
                hint="Instale o pacote `whois` (traz o mkpasswd) ou `python3-bcrypt`.")
        r = subprocess.run([mk, "-m", "bcrypt", "-s"], input=senha,
                           capture_output=True, text=True)
        h = r.stdout.strip()
    if not h.startswith(("$2b$", "$2y$")):
        die("hash bcrypt em formato inesperado — firewall ficaria sem GUI")
    return h


def cert_autoassinado(dominio: str) -> tuple[str, str]:
    """Par PEM da GUI do OPNsense, em base64 (é como o config.xml guarda). A
    chave privada só toca um diretório temporário 0700, apagado na saída."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        k, c = Path(d) / "k", Path(d) / "c"
        r = subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
             "ec_paramgen_curve:prime256v1", "-nodes", "-days", "825",
             "-subj", f"/CN={dominio}",
             "-addext", f"subjectAltName=DNS:{dominio},DNS:*.{dominio}",
             "-keyout", str(k), "-out", str(c)],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            die("openssl falhou ao gerar o certificado da GUI")
        return (base64.b64encode(c.read_bytes()).decode(),
                base64.b64encode(k.read_bytes()).decode())


def segredos_opnsense(existente: dict | None, ssh_pub: str, dominio: str,
                      cache: dict, trocar: bool = False, admin_user: str = "",
                      ) -> tuple[dict, list[tuple[str, str, str]]]:
    """Valor já presente no vault é preservado. `cache` faz prod e dev
    compartilharem o mesmo valor — e perguntar uma vez só."""
    e = existente or {}
    out: dict[str, str] = {}
    humanas: list[tuple[str, str, str]] = []

    pw = e.get("opnsense_admin_password", "")
    tem_hash = bool(e.get("opnsense_admin_password_hash"))
    if tem_hash and not trocar:
        out["opnsense_admin_password_hash"] = e["opnsense_admin_password_hash"]
    else:
        # Hash e senha nascem juntos: senha nova com hash antigo seria
        # credencial entregue que não abre nada.
        if "admin_pw" not in cache:
            novo = perguntar_senha("OPNsense — admin nomeado (GUI, SSH e sudo)",
                                   gen("wifi"), atual=tem_hash, minimo=MINIMO_ADMIN,
                                   usuarios=(admin_user,))
            cache["admin_pw"] = pw if novo is None else novo
            cache["admin_hash"] = (e["opnsense_admin_password_hash"] if novo is None
                                   else bcrypt_hash(novo))
        pw = cache["admin_pw"]
        out["opnsense_admin_password_hash"] = cache["admin_hash"]
    out["opnsense_admin_password"] = pw
    if pw:
        humanas.append(("OPNsense — admin nomeado (GUI e sudo)", "opnsense_admin_password", pw))

    tem_root = bool(e.get("opnsense_root_password_hash"))
    if tem_root and not trocar:
        out["opnsense_root_password_hash"] = e["opnsense_root_password_hash"]
    else:
        if "root_hash" not in cache:
            print("\n  OPNsense: a senha de root que você definiu na instalação. O apply")
            print("  a grava como hash; outra senha aqui troca a de root do firewall.")
            if tem_root:
                print(f"    {_c('90', 'Enter mantém a atual.')}")
            while True:
                a = ask_secret("Senha de root do OPNsense", obrigatorio=not tem_root)
                if not a:
                    cache["root_hash"] = e["opnsense_root_password_hash"]
                    break
                if len(a) < MINIMO_ADMIN or senha_recusada(a, (admin_user,)):
                    print(f"    (mínimo {MINIMO_ADMIN} caracteres, diferente do usuário e de senha"
                          " óbvia — o apply grava esta como a nova senha de root)")
                    continue
                if a == ask_secret("Repita"):
                    cache["root_hash"] = bcrypt_hash(a)
                    break
                print("    (não conferem)")
        out["opnsense_root_password_hash"] = cache["root_hash"]

    if e.get("opnsense_pppoe_password_b64"):
        out["opnsense_pppoe_password_b64"] = e["opnsense_pppoe_password_b64"]
    else:
        if "pppoe" not in cache:
            print(f"    {_c('90', 'Conta do PROVEDOR. Enter deixa em branco; o playbook acusa depois.')}")
            v = ask_secret("Senha PPPoE do provedor", obrigatorio=False)
            cache["pppoe"] = base64.b64encode(v.encode()).decode() if v else ""
        out["opnsense_pppoe_password_b64"] = cache["pppoe"]

    out["opnsense_admin_authorizedkeys_b64"] = (
        e.get("opnsense_admin_authorizedkeys_b64")
        or base64.b64encode((ssh_pub.strip() + "\n").encode()).decode())

    if e.get("opnsense_gui_cert_crt_b64") and e.get("opnsense_gui_cert_key_b64"):
        out["opnsense_gui_cert_crt_b64"] = e["opnsense_gui_cert_crt_b64"]
        out["opnsense_gui_cert_key_b64"] = e["opnsense_gui_cert_key_b64"]
    else:
        if "cert" not in cache:
            cache["cert"] = cert_autoassinado(dominio)
        out["opnsense_gui_cert_crt_b64"], out["opnsense_gui_cert_key_b64"] = cache["cert"]

    return out, humanas


# ---------------------------------------------------------------------------
# Entrada
# ---------------------------------------------------------------------------
def ask(label: str, default: str = "", *, obrigatorio: bool = True) -> str:
    sufixo = f" [{default}]" if default else ""
    while True:
        try:
            v = input(f"  {label}{sufixo}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            die("interrompido — nada foi escrito")
        v = v or default
        if v or not obrigatorio:
            return v
        print("    (obrigatório)")


def senha_recusada(senha: str, usuarios: tuple[str, ...] = ()) -> bool:
    """Igual (sem distinguir caixa) ao nome de usuário ou a um padrão óbvio."""
    proibidas = {p.casefold() for p in (*SENHAS_PROIBIDAS, *usuarios) if p}
    return senha.casefold() in proibidas


def perguntar_senha(descricao: str, sugestao: str, *, atual: bool = False,
                    minimo: int = 8, maximo: int | None = None,
                    usuarios: tuple[str, ...] = ()) -> str | None:
    """Senha que uma pessoa usa. Enter aceita a sugestão — ou, com `atual`,
    mantém a do vault (devolve None, sem exibi-la). Digitada: sem eco, duas
    vezes, dentro dos limites, e diferente do nome de usuário (`usuarios`) e
    dos padrões óbvios (SENHAS_PROIBIDAS)."""
    print(f"\n  {descricao}")
    if atual:
        print(f"    {_c('90', 'Enter mantém a atual.')}")
    else:
        print(f"    sugestão: {sugestao}   {_c('90', '(Enter aceita)')}")
    while True:
        v = ask_secret("Senha", obrigatorio=False)
        if not v:
            return None if atual else sugestao
        if len(v) < minimo or (maximo and len(v) > maximo):
            faixa = f"{minimo} a {maximo}" if maximo else f"no mínimo {minimo}"
            print(f"    (precisa ter {faixa} caracteres)")
            continue
        if senha_recusada(v, usuarios):
            print("    (igual ao nome de usuário ou a uma senha óbvia — escolha outra)")
            continue
        if v == ask_secret("Repita"):
            return v
        print("    (não conferem)")


def perguntar_ssid(descricao: str, padrao: str) -> str:
    while True:
        v = ask(descricao, "" if padrao.lower() in SSID_EXEMPLO else padrao)
        if v.lower() in SSID_EXEMPLO:
            print("    (nome de exemplo do repositório — o validate_vault.yml o recusa)")
            continue
        return v


def ask_secret(label: str, *, obrigatorio: bool = True) -> str:
    """Lê sem eco. NUNCA passe segredo como argumento de comando: argumento
    aparece em `ps` para qualquer usuário da máquina."""
    import getpass

    while True:
        try:
            v = getpass.getpass(f"  {label}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            die("interrompido — nada foi escrito")
        if v or not obrigatorio:
            return v
        print("    (obrigatório, ou Enter duas vezes para deixar vazio)")


def confirm(label: str, *, default: bool = True) -> bool:
    d = "S/n" if default else "s/N"
    v = input(f"  {label} [{d}]: ").strip().lower()
    return default if not v else v.startswith("s")


# ---------------------------------------------------------------------------
# Escrita segura
# ---------------------------------------------------------------------------
def gitignored(path: Path) -> bool:
    """O repositório já foi contaminado uma vez por arquivo gerado em caminho
    errado. Nenhuma saída é escrita sem esta checagem passar."""
    r = subprocess.run(
        ["git", "check-ignore", "-q", str(path)], cwd=REPO, capture_output=True
    )
    return r.returncode == 0


# ---------------------------------------------------------------------------
# Fase 1 — pré-voo
# ---------------------------------------------------------------------------
OBRIGATORIAS = {
    "ansible-vault": "pip install ansible-core",
    "ansible-playbook": "pip install ansible-core",
    "ssh-keygen": "pacote openssh-client / openssh",
}
OPCIONAIS = {
    "terraform": "https://developer.hashicorp.com/terraform/install",
    "docker": "https://docs.docker.com/engine/install/",
    "yamllint": "pip install yamllint",
    "ansible-lint": "pip install ansible-lint",
    "shellcheck": "pacote shellcheck / ShellCheck",
}


def preflight(dry: bool) -> None:
    step("1. Pré-voo")

    if sys.version_info < (3, 9):
        die(f"Python 3.9+ necessário (rodando {sys.version.split()[0]})")
    ok(f"python {sys.version.split()[0]}")

    try:
        import yaml  # noqa: F401
    except ImportError:
        die(
            "PyYAML ausente",
            hint="pip install pyyaml  (vem junto com o ansible-core)",
        )
    ok("PyYAML")

    faltando = [t for t in OBRIGATORIAS if not shutil.which(t)]
    if faltando:
        for t in faltando:
            print(f"      {t}: {OBRIGATORIAS[t]}", file=sys.stderr)
        die(f"ferramenta obrigatória ausente: {', '.join(faltando)}")
    ok(f"obrigatórias presentes ({', '.join(OBRIGATORIAS)})")

    for t, como in OPCIONAIS.items():
        if not shutil.which(t):
            warn(f"{t} ausente — {como}")

    # Só um aviso: o gate é assunto do CLAUDE.md, mas quem roda o bootstrap está
    # justamente montando o clone, e é o melhor momento para lembrar.
    r = subprocess.run(
        ["git", "config", "core.hooksPath"], cwd=REPO, capture_output=True, text=True
    )
    if r.stdout.strip() != ".githooks":
        warn("gate de pre-commit inativo — rode `make hooks`")


# ---------------------------------------------------------------------------
# Fase 2 — respostas
# ---------------------------------------------------------------------------
def perguntar_respostas(anterior: dict | None = None) -> str:
    """Monta o arquivo de respostas a partir do template, substituindo os
    marcadores. Com `anterior` (o arquivo de hoje, no --reconfigure), cada
    pergunta sugere o valor atual; linha cuja resposta ficou na sugestão, ou
    que não é pergunta, leva o valor antigo, e chave que o template não tem
    entra no fim da seção dela. Devolve o texto; quem grava é o chamador."""
    import yaml

    texto = ANSWERS_TEMPLATE.read_text()
    reconfigurando = bool(anterior)
    anterior = anterior or {}
    respostas: dict[str, str] = {}
    sugestoes: dict[str, str] = {}
    # Pergunta cuja sugestão não é o valor do arquivo: a resposta vale sempre.
    sem_valor_atual: set[str] = set()

    def no_anterior(caminho) -> tuple[bool, object]:
        no = anterior
        for c in caminho:
            if not isinstance(no, dict) or c not in no:
                return False, None
            no = no[c]
        return True, no

    def atual(caminho: str, padrao: str = "") -> str:
        # Vazio no arquivo é valor: não ressuscita o padrão.
        existe, valor = no_anterior(caminho.split("."))
        return padrao if not existe else "" if valor is None else str(valor)

    def perguntar(chave: str, rotulo: str, sugestao: str = "", **kw) -> str:
        sugestoes[chave] = sugestao
        respostas[chave] = ask(rotulo, sugestao, **kw)
        return respostas[chave]

    print(
        "\n  Estas respostas ficam em IaC/homelab.local.yml (gitignorado).\n"
        "  Nenhum segredo entra nele — senhas e tokens vão direto para o vault.\n"
    )

    perguntar("DOMINIO", "Domínio do lab (ex.: homelab.example)", atual("dominio"))
    perguntar("ADMIN_USER", "Usuário administrativo do OPNsense", atual("admin_user", "netadmin"))
    perguntar("ADMIN_EMAIL", "E-mail para alertas do Proxmox", atual("email_alerta"))
    # Sem padrão de propósito: é o usuário que 00-node-bootstrap.yml CRIA
    # nos nós do Swarm e o mesmo pelo qual o hosts.ini os alcança.
    perguntar("SSH_USER", "Usuário de sistema nos nós do Swarm", atual("ssh_user"))

    # O prefixo vem ANTES da rede de hoje porque os convidados (manager,
    # worker, NAS, dev) não existem antes do Terraform: num parque novo — o
    # único caminho suportado — eles nascem já no endereço-alvo, e é nele que
    # o Ansible os alcança. O padrão é esse endereço; Enter aceita.
    print(
        _c("1", "\n  Rede-ALVO — o plano de VLANs.")
        + "\n  O prefixo abaixo vira <prefixo>.<vlan>.x nos endereços-alvo."
    )
    # Gateway-alvo fora do formato <prefixo>.20.1 não cabe numa sugestão: a
    # pergunta fica sem ela, vazio mantém a rede_alvo antiga inteira e qualquer
    # prefixo digitado vale (inclusive o padrão). Faltando linha da rede_alvo,
    # vazio a preencheria com '.20.x': aí a pergunta é obrigatória. Sem gateway
    # no arquivo, a sugestão é só o padrão, e a resposta vale para todas as linhas.
    gateway_alvo = atual("rede_alvo.gateway")
    fora_do_formato = bool(gateway_alvo) and not gateway_alvo.endswith(".20.1")
    completa = all(no_anterior(("rede_alvo", k))[0] for k in ("gateway", "manager", "worker", "omv", "dev"))
    mantem = fora_do_formato and completa
    if mantem:
        print(f"  A rede-alvo atual (gateway {gateway_alvo}) não segue <prefixo>.20.1: vazio a mantém.")
    if not gateway_alvo or (fora_do_formato and not completa):
        sem_valor_atual.add("ALVO_PREFIXO")
    prefixo = perguntar(
        "ALVO_PREFIXO", "Prefixo das VLANs (ex.: 192.168)",
        "" if fora_do_formato else gateway_alvo.removesuffix(".20.1") or "192.168",
        obrigatorio=not mantem,
    ) or "192.168"

    print(
        _c("1", "\n  Rede de HOJE — é por onde o Ansible vai alcançar os hosts.")
        + "\n  Convidados criados pelo Terraform já vêm com o endereço-alvo."
    )
    perguntar("ATUAL_GATEWAY", "Gateway atual (quem roteia hoje)", atual("rede_atual.gateway"))
    perguntar("ATUAL_MANAGER", "IP do nó manager do Swarm", atual("rede_atual.manager", f"{prefixo}.20.10"))
    perguntar("ATUAL_WORKER", "IP do worker", atual("rede_atual.worker", f"{prefixo}.20.11"), obrigatorio=False)
    perguntar("ATUAL_HV1", "IP do hypervisor primário", atual("rede_atual.hypervisor1"))
    perguntar("ATUAL_HV2", "IP do hypervisor secundário", atual("rede_atual.hypervisor2"), obrigatorio=False)
    perguntar("ATUAL_OMV", "IP do NAS/OMV", atual("rede_atual.omv", f"{prefixo}.20.15"), obrigatorio=False)
    perguntar("ATUAL_OPNSENSE", "IP do OPNsense", atual("rede_atual.opnsense"), obrigatorio=False)
    perguntar("ATUAL_OPENWRT", "IP do OpenWrt", atual("rede_atual.openwrt"), obrigatorio=False)
    perguntar("ATUAL_DEV", "IP do CT de desenvolvimento", atual("rede_atual.dev", f"{prefixo}.20.20"),
              obrigatorio=False)

    # Sim ou não, e não um IP: a fonte interna de cada host é o gateway da rede
    # dele (`ansible_facts.default_ipv4.gateway`, em inventories/_common/all.yml).
    # Um IP único deixava sem NTP quem não é da LAN, bloqueado entre VLANs.
    print(
        "\n  Sim se o firewall serve NTP no gateway de cada VLAN; não enquanto"
        "\n  não roteia (ficam só as fontes públicas)."
    )
    # A sugestão é o que o render lê (bool do valor): false/no/'' sugerem não.
    # Sim mantido sobre valor legado (um IP) leva o valor antigo, como as demais.
    existe, ntp = no_anterior(("rede_atual", "ntp_interno"))
    sugestoes["ATUAL_NTP"] = "sim" if not existe or ntp else ""
    respostas["ATUAL_NTP"] = (
        "sim" if confirm("Usar o gateway de cada host como NTP interno",
                         default=bool(sugestoes["ATUAL_NTP"])) else ""
    )

    print(_c("1", "\n  Nomes dos nós Proxmox — o Terraform os usa como destino."))
    perguntar("HV1_NOME", "Nome do nó primário", atual("nos.primario.nome"))
    perguntar("HV2_NOME", "Nome do nó secundário", atual("nos.secundario.nome"), obrigatorio=False)

    # Estas quatro eram, até aqui, edição manual do hosts.ini depois do
    # bootstrap — e o playbook do Proxmox aborta sem as duas primeiras. Toda
    # pergunta feita aqui é um passo a menos no runbook de instalação, que é o
    # motivo de o bootstrap existir.
    print(
        _c("1", "\n  Proxmox — storage de backup e NIC de WAN.")
        + "\n  Enter aceita o padrão; o hosts.ini gerado leva os valores para"
        "\n  [all:vars], onde 00-proxmox-setup.yml e 06-backup.yml os leem."
    )
    # UM id por nó: o share no NAS é o mesmo, mas cada hipervisor o
    # registra com o próprio id de storage — é o que o inventário de
    # exemplo já dizia ("os dois nós referenciam o mesmo share por nomes
    # diferentes") sem que nada no gerador tratasse. Em [all:vars], o
    # segundo nó reescrevia o próprio storage.cfg com o id do primeiro.
    perguntar("BACKUP_STORAGE_1", "Id do storage de backup no nó primário",
              atual("proxmox.backup_storage_primario", "nas-backup"))
    perguntar("BACKUP_STORAGE_2", "Id do storage de backup no nó secundário",
              atual("proxmox.backup_storage_secundario", "nas-backup"))
    perguntar("BACKUP_SHARE", "Nome do share CIFS no NAS (o mesmo nos dois)",
              atual("proxmox.backup_share", "backup"))
    perguntar("WAN_IFACE", "Interface física de WAN (fora da bridge; vazio se não houver)",
              atual("proxmox.wan_interface"), obrigatorio=False)

    respostas["DATA"] = date.today().isoformat()

    def em_linha(valor) -> str:
        if valor is None:
            return ""
        return yaml.safe_dump(valor, allow_unicode=True, default_flow_style=True, sort_keys=False,
                              width=float("inf")).removesuffix("\n...\n").strip()

    # Caminho de cada chave do template pelo recuo de 2 espaços; e as que têm
    # pergunta nelas ou abaixo delas.
    linhas: list[tuple[str, re.Match | None, tuple]] = []
    com_pergunta: set[tuple] = set()
    caminho: tuple = ()
    for linha in texto.splitlines():
        m = re.match(r"( *)(\w+):(.*)", linha)
        if m:
            caminho = caminho[: len(m[1]) // 2] + (m[2],)
            if "@@" in m[3]:
                com_pergunta.update(caminho[:i] for i in range(1, len(caminho) + 1))
        linhas.append((linha, m, caminho))

    saida: list[str] = []
    caminhos: list[tuple | None] = []
    secoes: set[tuple] = set()
    for linha, m, caminho in linhas:
        if m:
            existe, valor = no_anterior(caminho)
            # Chave sem pergunta que o operador tirou fica fora: o valor de
            # exemplo do template seria um PCI id ou SSID errado, sem aviso.
            if reconfigurando and not existe and caminho not in com_pergunta:
                continue
            if not m[3].strip():
                secoes.add(caminho)
            elif existe and all(respostas[k] == sugestoes[k] and k not in sem_valor_atual
                                for k in re.findall(r"@@(\w+)@@", m[3])):
                linha = f"{m[1]}{m[2]}: {em_linha(valor)}"
        elif not linha.strip() and saida and not saida[-1].strip():
            continue  # seção tirada deixaria duas linhas em branco seguidas
        for chave, valor in respostas.items():
            linha = linha.replace(f"@@{chave}@@", valor)
        saida.append(linha)
        caminhos.append(caminho if m else None)

    # Chave que o operador acrescentou e o template não tem: no fim da seção
    # dela, ou do arquivo se for de primeiro nível. Subseções antes: no mesmo
    # ponto de inserção, a mais funda vem primeiro, senão muda de pai.
    depois: dict[int, list[str]] = {}

    def acrescentar(no: dict, pai: tuple) -> None:
        for chave, valor in no.items():
            if pai + (chave,) in secoes and isinstance(valor, dict):
                acrescentar(valor, pai + (chave,))
        for chave, valor in no.items():
            if pai + (chave,) not in caminhos:
                fim = max((i for i, c in enumerate(caminhos) if c and len(c) > len(pai) and c[: len(pai)] == pai),
                          default=caminhos.index(pai)) if pai else len(saida)
                bloco = yaml.safe_dump({chave: valor}, allow_unicode=True, sort_keys=False).splitlines()
                depois.setdefault(fim, [] if pai else [""]).extend("  " * len(pai) + b for b in bloco)

    acrescentar(anterior, ())
    # Seção que ficou sem nenhuma linha abaixo leva o valor do arquivo (`{}`),
    # e não vira None, que o render não aceita.
    for i, c in enumerate(caminhos):
        if c in secoes and i not in depois and not any(d and len(d) > len(c) and d[: len(c)] == c for d in caminhos):
            existe, valor = no_anterior(c)
            if existe:
                saida[i] = f"{'  ' * (len(c) - 1)}{c[-1]}: {em_linha(valor)}"
    texto = "\n".join([l for i, linha in enumerate(saida) for l in [linha, *depois.get(i, [])]]
                      + depois.get(len(saida), []))
    # Resposta vazia deixa `chave: ` com espaço no fim, e o yamllint do
    # `make check` reprova o arquivo inteiro.
    return "\n".join(linha.rstrip() for linha in texto.splitlines()) + "\n"


def respostas_de(texto: str) -> dict:
    import yaml

    dados = yaml.safe_load(texto) or {}
    dados.setdefault("dominio_admin_user", dados.get("admin_user", "netadmin"))
    dados.setdefault("alerta_email", dados.get("email_alerta", ""))
    return dados


def carregar_respostas(texto: str) -> dict:
    dados = respostas_de(texto)
    for secao in ("dominio", "rede_atual", "rede_alvo", "nos"):
        if secao not in dados:
            die(
                f"seção '{secao}' ausente em {ANSWERS.relative_to(REPO)}",
                hint="Apague o arquivo e rode de novo para recriá-lo.",
            )
    return dados


# ---------------------------------------------------------------------------
# Fase 3 — segredos
# ---------------------------------------------------------------------------
def montar_segredos(existente: dict | None, ssh_pub: str, dominio: str,
                    cache: dict, resp: dict | None = None, trocar: bool = False,
                    ) -> tuple[dict, list[tuple[str, str, str]], set[str]]:
    """Devolve (segredos, credenciais_humanas, trocadas). Chave já presente no
    vault é PRESERVADA — salvo, com `trocar`, as que uma pessoa digita, que
    são perguntadas de novo (Enter mantém). `trocadas` são as que mudaram e
    precisam sobrescrever o vault."""
    step("3. Segredos")
    e = existente or {}
    usuarios = tuple(u for u in ((resp or {}).get("ssh_user", ""),
                                 (resp or {}).get("dominio_admin_user", "")) if u)
    segredos: dict[str, str] = {}
    humanas: list[tuple[str, str, str]] = []
    trocadas: set[str] = set()
    preservadas = 0

    for chave, tipo, humano, descricao in GENERATED:
        if not humano:
            if e.get(chave):
                segredos[chave] = e[chave]
                preservadas += 1
            else:
                segredos[chave] = gen(tipo)
            continue
        if e.get(chave) and not trocar:
            valor = e[chave]
            preservadas += 1
        else:
            if chave not in cache:
                minimo, maximo = LIMITES_SENHA.get(chave, (8, None))
                novo = perguntar_senha(descricao, gen("wifi"), atual=bool(e.get(chave)),
                                       minimo=minimo, maximo=maximo, usuarios=usuarios)
                cache[chave] = e[chave] if novo is None else novo
            valor = cache[chave]
            if valor != e.get(chave):
                trocadas.add(chave)
        segredos[chave] = valor
        humanas.append((descricao, chave, valor))

    ok(f"{len(GENERATED) - preservadas} definidos agora, {preservadas} preservados do vault atual")

    wifi_resp = (resp or {}).get("wifi", {}) or {}
    for chave, campo, descricao in WIFI_SSIDS:
        if e.get(chave) and not trocar:
            segredos[chave] = e[chave]
            continue
        if chave not in cache:
            cache[chave] = perguntar_ssid(descricao, e.get(chave) or wifi_resp.get(campo, ""))
        segredos[chave] = cache[chave]
        if segredos[chave] != e.get(chave):
            trocadas.add(chave)

    pendentes = [
        (c, l, u, n) for c, l, u, n in EXTERNAL if not (existente or {}).get(c)
    ]
    if pendentes:
        print(
            f"\n  {len(pendentes)} valores vêm de um console externo e não têm"
            " como ser gerados.\n  Enter deixa em branco; o validate_vault.yml"
            " avisa depois do que faltou.\n"
        )
        for chave, label, url, nota in pendentes:
            if url:
                print(f"    {_c('90', url)}")
            if nota:
                print(f"    {_c('90', nota)}")
            segredos[chave] = ask_secret(label, obrigatorio=False)
            print()
    for chave, *_ in EXTERNAL:
        segredos.setdefault(chave, (existente or {}).get(chave, ""))

    opn, opn_humanas = segredos_opnsense(existente, ssh_pub, dominio, cache, trocar,
                                         admin_user=(resp or {}).get("dominio_admin_user", ""))
    segredos.update(opn)
    humanas += opn_humanas
    for k in ("opnsense_admin_password", "opnsense_admin_password_hash",
              "opnsense_root_password_hash"):
        if opn.get(k) and opn[k] != e.get(k):
            trocadas.add(k)
    # O hash do ntfy sai de render_vault, da senha trocada: sem ele em `trocadas`
    # o completar manteria o hash antigo e o login do ntfy daria 401.
    trocadas |= {f"{k}_hash" for k in list(trocadas) if k.startswith("ntfy_")}
    return segredos, humanas, trocadas


# ---------------------------------------------------------------------------
# Fase 4 — renderização
# ---------------------------------------------------------------------------
def yaml_valor(v) -> str:
    import yaml

    return yaml.safe_dump(v, allow_unicode=True, default_flow_style=True).strip()


def render_vault(env: str, resp: dict, seg: dict, ssh_pub: str) -> str:
    d = resp["dominio"]
    # dev e prod usam segredos DIFERENTES para os valores que isolam ambiente;
    # reusar o de prod em dev anula o isolamento. Só o que é identidade
    # (domínio, chave SSH, usuário) é compartilhado.
    def por_ambiente(chave: str) -> str:
        v = seg[chave]
        if env == "dev" and chave in POR_AMBIENTE:
            # Gerada: valor próprio pelo tipo declarado em GENERATED (hex não
            # quebra URL). Externa (ex.: token da Cloudflare): segue o vault.
            tipo = next((t for c, t, _h, _d in GENERATED if c == chave), None)
            return gen(tipo) if tipo else v
        return v

    linhas = [
        "---",
        f"# Gerado por IaC/bootstrap/bootstrap.py em {date.today().isoformat()}",
        f"# Ambiente: {env}. Cifrado com ansible-vault; a senha está em",
        "# ansible/.ansible_vault_pass (gitignorado — faça backup dele!).",
        "#",
        "# Editar:  ansible-vault edit inventories/%s/group_vars/all/vault.yml" % env,
        "# Rodar o bootstrap de novo só COMPLETA este arquivo (chave vazia ou",
        "# ausente); valor preenchido só muda com `make bootstrap ARGS=--senhas`.",
        "",
        f"homelab_domain: {d}",
        f"ssh_public_key: {ssh_pub!r}",
        "",
        "# Usuário só leitura (PVEAuditor) do exporter do Proxmox; a senha vem abaixo.",
        "pve_exporter_user: 'prometheus@pve'",
        "",
    ]
    ntfy_senhas = {}
    for chave, _t, _h, _d in GENERATED:
        valor = por_ambiente(chave)
        if chave.startswith("ntfy_"):
            ntfy_senhas[chave] = valor  # o hash sai da MESMA senha escrita aqui
        linhas.append(f"{chave}: {valor!r}")
    linhas += [
        "",
        "# O hulk monta o NAS com o MESMO usuário SMB do backup do Proxmox",
        "# (`omv_backup_user` = `gpu_nas_user`): uma conta no OMV, uma senha. Duas",
        "# chaves, um valor, para o 08-gpu-host.yml não divergir do 00-omv-setup.yml.",
        f"kamartaj_smb_password: {por_ambiente('proxmox_backup_share_password')!r}",
        "",
        "# ntfy: o servidor lê o hash bcrypt (auth-users), nunca a senha.",
    ]
    for chave, valor in ntfy_senhas.items():
        linhas.append(f"{chave}_hash: {bcrypt_hash(valor)!r}")
    linhas.append("")
    for chave, _l, _u, _n in EXTERNAL:
        linhas.append(f"{chave}: {seg.get(chave, '')!r}")
    linhas += [
        "",
        "# SSIDs — nome da rede, não segredo, mas ficam junto da senha.",
        f"wifi_main_ssid: {seg.get('wifi_main_ssid') or resp.get('wifi', {}).get('main', 'homelab')!r}",
        f"wifi_iot_ssid: {seg.get('wifi_iot_ssid') or resp.get('wifi', {}).get('iot', 'homelab-iot')!r}",
        f"wifi_media_ssid: {seg.get('wifi_media_ssid') or resp.get('wifi', {}).get('media', 'homelab-media')!r}",
        f"wifi_guest_ssid: {seg.get('wifi_guest_ssid') or resp.get('wifi', {}).get('guest', 'homelab-guest')!r}",
        "",
        "# OPNsense — hashes bcrypt e valores em base64 (como o config.xml guarda).",
        f"opnsense_admin_username: {resp['dominio_admin_user']!r}",
        "opnsense_admin_fullname: 'Administrador do homelab'",
        f"opnsense_admin_password: {seg.get('opnsense_admin_password', '')!r}",
    ]
    for chave in OPNSENSE_SEGREDOS:
        linhas.append(f"{chave}: {seg.get(chave, '')!r}")
    linhas += [
        "",
        "# Topologia consumida pelo template do OPNsense.",
        "dhcp_static_maps: []",
        "dns_redirect_bypass_ips: []",
        "opnsense_dns_redirect_enabled: true",
        f"opnsense_dns_redirect_target: {resp['rede_alvo']['gateway']!r}",
        "unbound_host_overrides_extra: []",
        "",
        f"proxmox_alert_email: {resp['alerta_email']!r}",
        "",
        "# Administradores do paperless e da galeria (04): o usuário do sistema e o",
        "# e-mail de alerta, que é o login da galeria.",
        f"paperless_admin_user: {resp['ssh_user']!r}",
        f"galeria_admin_email: {resp['alerta_email']!r}",
        f"galeria_admin_name: {resp['ssh_user']!r}",
        "",
    ]
    return "\n".join(linhas)


def render_local_all(resp: dict) -> str:
    """group_vars/all/99-local.yml: o que é do operador e não pode morar no
    00-common.yml versionado. `system_user` precisa ser o mesmo `ssh_user` do
    hosts.ini — um cria a conta, o outro entra por ela.

    `mgmt_allowed_cidrs`: quem chega às portas administrativas dos nós do
    Swarm (9000 do Portainer, 1514 do syslog) — tasks/docker_user_rules.yml.
    O syslog vem do firewall e do NAS (VLAN 20) e do Proxmox (LAN), e o
    operador está na LAN: uma faixa só fechava a porta a alguém (13/10/2026).
    LAN = gateway atual /24 (máscara fixa no template do OPNsense); homelab =
    gateway-alvo /cidr; gerência = <prefixo>.10.0/24, pela convenção
    <prefixo>.<vlan>.x do prefixo perguntado no passo de rede.

    `traefik_admin_cidrs`: quem chega às GUIs de equipamento e ao Portainer
    publicados pelo Traefik (middleware `rede-admin`, rotas.yml.j2). É a
    `mgmt_allowed_cidrs` mais a MAIN (<prefixo>.30.0/24), de onde o operador
    acessa. Sem a lista, o Traefik na VLAN 20 fazia a ponte de qualquer VLAN
    que o alcança (MEDIA, IoT) até a gerência (15/10/2026)."""
    import ipaddress

    alvo = resp["rede_alvo"]
    prefixo = ".".join(alvo["gateway"].split(".")[:2])
    redes = [
        ipaddress.ip_interface(f"{resp['rede_atual']['gateway']}/24").network,
        ipaddress.ip_network(f"{prefixo}.10.0/24"),
        ipaddress.ip_interface(f"{alvo['gateway']}/{alvo['cidr']}").network,
    ]
    linhas = "".join(f"  - {r}\n" for r in redes)
    admin = "".join(f"  - {r}\n" for r in redes + [ipaddress.ip_network(f"{prefixo}.30.0/24")])
    return (
        f"# Gerado por IaC/bootstrap/bootstrap.py em {date.today().isoformat()}.\n"
        "# NÃO versionado. Vence o 00-common.yml ao lado (ordem alfabética).\n"
        f"system_user: {resp['ssh_user']!r}\n"
        "# LAN, gerência (VLAN 10) e homelab (VLAN 20): ver render_local_all.\n"
        f"mgmt_allowed_cidrs:\n{linhas}"
        "# A lista acima mais a MAIN (VLAN 30): ver render_local_all.\n"
        f"traefik_admin_cidrs:\n{admin}"
    )


# O NAS nasce da imagem cloud do Debian: o cloud-init põe a chave no usuário
# padrão `debian` (sudo sem senha) e recusa root ("Please login as the user
# debian"). O 00-omv-setup.yml usa `become`, então entra por ele.
def render_hosts(env: str, resp: dict) -> str:
    a = resp["rede_atual"]
    n = resp["nos"]
    usuario = resp["ssh_user"]

    def linha(nome: str, ip: str, user: str = "", extra: str = "") -> str:
        if not ip:
            return f"# {nome} ansible_host=<PREENCHER> ansible_user={user or usuario}"
        return f"{nome} ansible_host={ip} ansible_user={user or usuario}{extra}"

    return f"""\
# Gerado por IaC/bootstrap/bootstrap.py em {date.today().isoformat()}
#
# Os IPs abaixo são os da rede COMO ELA É HOJE — é por aqui que o Ansible
# alcança os hosts. O plano de VLANs (rede-alvo) vive em group_vars/network/
# e descreve o destino, não o presente. Confundir os dois produz timeout de SSH,
# cujo sintoma não diz nada sobre a causa.

[homelab_managers]
{linha("node1", a["manager"])}

[homelab_workers]
{linha("node2", a.get("worker", ""))}

[opnsense]
{linha("opnsense", a.get("opnsense", ""), resp["dominio_admin_user"])}

[openwrt]
{linha("openwrt", a.get("openwrt", ""), "root", " ansible_shell_type=sh")}

[proxmox]
{linha(n["primario"]["nome"], a.get("hypervisor1", ""), "root", _wan(resp) + _storage(resp, 1) + _pci(resp, 1))}
{linha(n.get("secundario", {}).get("nome", "hv2"), a.get("hypervisor2", ""), "root", _storage(resp, 2) + _pci(resp, 2))}

[omv]
{linha("omv", a.get("omv", ""), "debian")}

{_gpu(env, resp, linha)}[homelab:children]
homelab_managers
homelab_workers

[network:children]
opnsense
openwrt

[all:vars]
{_ntp(a)}
{_proxmox_vars(resp)}"""


def _gpu(env: str, resp: dict, linha) -> str:
    """Grupo [gpu] de prod, a partir de `gpu:` nas respostas. Vazio, não emite
    nada: a adoção sem estado compara o texto gerado, e um byte novo deixaria
    em conflito todo clone gerado antes desta seção existir. Dev não recebe o
    grupo, porque o servidor de GPU é um só e vive em prod."""
    hosts = resp.get("gpu") or []
    if env != "prod" or not hosts:
        return ""
    if not isinstance(hosts, list) or not all(isinstance(h, dict) and h.get("nome") for h in hosts):
        die("seção gpu inválida nas respostas: lista de {nome, ip, usuario}, nome obrigatório")
    linhas = "".join(linha(h.get("nome", ""), h.get("ip", ""), h.get("usuario", "")) + "\n" for h in hosts)
    return ("# Servidor de GPU sob demanda. FORA de [homelab:children] de propósito:\n"
            "# o 01-bootstrap-os e o Swarm não se aplicam a ele (playbooks/08-gpu-host.yml).\n"
            f"[gpu]\n{linhas}\n")


def _ntp(atual: dict) -> str:
    """NTP interno: liga ou não. Opcional de propósito: `inventories/_common/all.yml`
    acrescenta as públicas do ntp.br como fallback, porque usar o firewall
    pressupõe que ele já roteia E tem o serviço de tempo ligado. Sem isso o host
    fica sem fonte, e relógio sem fonte não dá erro — derrapa.

    Qualquer valor não vazio liga: respostas antigas guardavam o IP do servidor,
    e continuam valendo sem pergunta nova."""
    ligado = bool(atual.get("ntp_interno"))
    cabecalho = (
        "# NTP interno = gateway da rede de cada host (o firewall). As públicas do\n"
        "# ntp.br entram como fallback via inventories/_common/all.yml.\n"
    )
    if not ligado:
        return cabecalho + "# ntp_interno=true   (desligado: só as fontes públicas)\n"
    return cabecalho + "ntp_interno=true\n"


def _url_secundaria(resp: dict) -> str:
    """Sem o IP do segundo hipervisor, a variável sai COMENTADA em vez de
    receber `https://:8006/`. Uma URL sem host é uma string não-vazia: passaria
    por qualquer checagem de "preenchido" e só falharia no apply, com erro de
    conexão que não aponta para o tfvars. Ausente, o Terraform cobra a variável
    obrigatória pelo nome — que é o desfecho desejado."""
    ip = resp["rede_atual"].get("hypervisor2", "")
    if not ip:
        return ('# Segundo hipervisor não informado no bootstrap. O Terraform vai\n'
                '# cobrar esta variável obrigatória; preencha antes do plan.\n'
                '# proxmox_api_url_secondary = "https://<IP-DO-NO-2>:8006/"')
    return f'proxmox_api_url_secondary = "https://{ip}:8006/"'


def _wan(resp: dict) -> str:
    """A NIC de WAN é atributo DO NÓ PRIMÁRIO, não do parque: é ele que faz o
    passthrough para o firewall. Como variável de host ela exclui a interface
    da bridge só onde isso é verdade — em `[all:vars]` excluiria também uma NIC
    homônima e em uso no secundário, que ficaria fora da bridge sem erro."""
    wan = (resp.get("proxmox", {}) or {}).get("wan_interface") or ""
    return f" proxmox_wan_interface={wan}" if wan else ""


def _pci(resp: dict, no: int) -> str:
    """Endereço PCI de cada dispositivo em passthrough, na linha do nó que o
    tem: as WANs no primário, a controladora SATA do NAS no secundário. Quem lê
    é o `00-proxmox-api-token.yml`, que cria o PCI mapping como root — o token
    do Terraform só pode usar hostpci por mapping. Valores reais, não defaults:
    um endereço errado aqui passa o dispositivo errado para a VM."""
    chaves = ("opnsense_wan_pci_id", "opnsense_wan2_pci_id") if no == 1 else ("omv_hba_pci_id",)
    return "".join(f" {k}={resp[k]}" for k in chaves if resp.get(k))


def _storage(resp: dict, no: int) -> str:
    """Id do storage de backup DESTE nó. Per-host porque os dois hipervisores
    registram o mesmo share do NAS com nomes diferentes — em `[all:vars]`, o
    `storage.cfg` do secundário sairia declarando o id do primário, e o vzdump
    apontaria para um storage que não existe ali."""
    px = resp.get("proxmox", {}) or {}
    valor = px.get(f"backup_storage_{'primario' if no == 1 else 'secundario'}") or ""
    return f" backup_storage={valor}" if valor else ""


def _proxmox_vars(resp: dict) -> str:
    """Variáveis que `playbooks/00-proxmox-setup.yml` e `playbooks/06-backup.yml`
    exigem do inventário. Nenhuma delas tem default no playbook: as duas
    primeiras abortam o play, e o gateway errado tira o hipervisor da rede.

    `proxmox_gateway_ip` é o gateway de HOJE, e não o da rede-alvo, porque
    acompanha o `ansible_host` de hoje no mesmo arquivo — misturar as duas
    redes num mesmo /etc/network/interfaces é o erro que o README do bootstrap
    descreve em "As duas redes"."""
    px = resp.get("proxmox", {}) or {}
    atual = resp["rede_atual"]
    vmids = px.get("backup_vmids") or []
    linhas = [
        "",
        "# Gateway que este hipervisor usa hoje. Escrito em /etc/network/interfaces",
        "# por 00-proxmox-setup.yml — ver a nota sobre `vlans` naquele playbook.",
        f"proxmox_gateway_ip={atual.get('gateway', '')}",
        "",
        "# O share é o mesmo nos dois nós; o ID DO STORAGE não — ele vai na",
        "# linha de cada host, porque cada hipervisor registra o share com o",
        "# próprio id. Ver `backup_storage` em hosts.ini.example.",
        f"proxmox_backup_share={px.get('backup_share', '')}",
    ]
    if vmids:
        linhas.append(f"backup_vmids=[{','.join(str(v) for v in vmids)}]")
    else:
        linhas += [
            "# Sem VMIDs declarados: 06-backup.yml aborta até esta lista existir,",
            "# o que é melhor do que agendar vzdump contra o convidado errado.",
            "# backup_vmids=[<VMID-1>,<VMID-2>]",
        ]
    # `proxmox_wan_interface` NÃO entra aqui: ela é per-host, e vai na linha do
    # nó primário em render_hosts. Em [all:vars] ela valeria também para o
    # secundário — que pode ter uma NIC de mesmo nome, em uso, e a veria
    # excluída da bridge sem erro nenhum.
    return "\n".join(linhas) + "\n"


def render_tfvars(resp: dict, seg: dict, ssh_pub: str) -> str:
    alvo = resp["rede_alvo"]
    n = resp["nos"]
    cidr = alvo.get("cidr", 24)

    def ip(chave: str, default: str = "") -> str:
        v = alvo.get(chave, default)
        return f"{v}/{cidr}" if v else ""

    orca = resp.get("orca") or {}
    hermes = resp.get("hermes") or {}
    scf_agenda = resp.get("scf_agenda") or {}
    midia = resp.get("midia") or {}

    return f"""\
# Gerado por IaC/bootstrap/bootstrap.py em {date.today().isoformat()}
#
# ⚠️ Os IPs aqui são os da rede-ALVO: o Terraform CRIA as VMs, então ele as cria
# já onde elas devem ficar. O inventário do Ansible usa os IPs atuais, porque
# precisa alcançar o que já existe. Os dois estarem diferentes é esperado até a
# migração de rede acontecer.

# Dois endpoints e dois pares de token: os hipervisores são independentes, não
# um cluster. Ver IaC/terraform/proxmox/providers.tf.
proxmox_api_url_primary   = "https://{resp["rede_atual"].get("hypervisor1", "")}:8006/"
{_url_secundaria(resp)}

# Os QUATRO tokens de API NÃO ficam aqui. Quem os cria e escreve é
# `IaC/ansible/playbooks/00-proxmox-api-token.yml`, em `tokens.auto.tfvars` —
# arquivo que o Terraform carrega sozinho pelo sufixo `.auto.tfvars`. Dois
# lugares gerando o mesmo segredo seria a falha de "duas verdades": a cópia que
# ficasse para trás só apareceria como 401 no `terraform plan`.

proxmox_ssh_username = "root"

proxmox_node_primary   = "{n["primario"]["nome"]}"
proxmox_node_secondary = "{n.get("secundario", {}).get("nome", "")}"

ssh_public_key = "{ssh_pub}"

docker_swarm_node01_ip = "{ip("manager")}"
docker_swarm_node02_ip = "{ip("worker")}"
omv_nas_ip             = "{ip("omv")}"
dev_node_ip            = "{ip("dev")}"
orca_node_ip           = "{ip("orca")}"
# CT do Orca: VMID e hostname reais (repo público: só aqui e no 99-local.yml do
# grupo orca). Sem resposta, 0 e "" falham na validation do variables.tf.
orca_vm_id             = {orca.get("vmid", 0)}
orca_hostname          = "{orca.get("hostname", "")}"
hermes_node_ip         = "{ip("hermes")}"
# CT do Hermes: mesma regra do Orca.
hermes_vm_id           = {hermes.get("vmid", 0)}
hermes_hostname        = "{hermes.get("hostname", "")}"
# CT da agenda (13-scf-agenda.yml): mesma regra do Orca. A imagem (tag e digest
# publicados pela fábrica) é preenchida à mão: sem ela, a validation falha.
scf_agenda_node_ip     = "{ip("scf_agenda")}"
scf_agenda_vm_id       = {scf_agenda.get("vmid", 0)}
scf_agenda_hostname    = "{scf_agenda.get("hostname", "")}"
scf_agenda_imagem      = ""
# CT da mídia (14-midia.yml): mesma regra do Orca.
midia_node_ip          = "{ip("midia")}"
midia_vm_id            = {midia.get("vmid", 0)}
midia_hostname         = "{midia.get("hostname", "")}"
swarm_gateway          = "{alvo["gateway"]}"
"""


def render_patterns(resp: dict) -> str:
    # O texto gerado, comentário incluído, é o que a primeira execução sem
    # estado reconhece como saída do bootstrap: mudar o cabeçalho deixa todo
    # clone antigo em conflito. Por isso ele fica como estava em 30/11/2026.
    nomes = [resp["nos"]["primario"]["nome"]]
    if resp["nos"].get("secundario", {}).get("nome"):
        nomes.append(resp["nos"]["secundario"]["nome"])
    nomes += resp.get("outros_hostnames", [])
    alt = "|".join(re.escape(x) for x in nomes if x)
    dom = re.escape(resp["dominio"])
    return f"""\
# Gerado por IaC/bootstrap/bootstrap.py em {date.today().isoformat()}.
# NÃO versionado — ver o cabeçalho de .githooks/secret-patterns.txt.
#
# ⚠️ Ao mudar hostname ou domínio, rode `make bootstrap` de novo ou edite aqui.
# Padrão desatualizado é pior que padrão nenhum: dá a sensação de proteção.

hostname de dispositivo%%\\b({alt})\\b%%^\\.githooks/
domínio real%%\\b({dom})\\b%%^\\.githooks/
"""


def render_credenciais(humanas: list[tuple[str, str, str]]) -> str:
    linhas = [
        "CREDENCIAIS GERADAS — mova para o gerenciador de senhas e APAGUE este arquivo.",
        "",
        "Só aparecem aqui as senhas que VOCÊ precisa conhecer para logar. As demais",
        "(JWT, chaves de assinatura, senhas de banco) existem apenas para o Ansible",
        "e nunca são exibidas — estão no vault, acessíveis com `ansible-vault view`.",
        "",
        f"Gerado em {date.today().isoformat()}. Arquivo 0600 e gitignorado.",
        "=" * 78,
        "",
    ]
    for descricao, chave, valor in humanas:
        linhas += [f"{descricao}", f"  ({chave})", f"  {valor}", ""]
    linhas += [
        "=" * 78,
        "Depois de salvar:  shred -u IaC/bootstrap/CREDENCIAIS.local.txt",
        "",
    ]
    return "\n".join(linhas)


# ---------------------------------------------------------------------------
# Fase 5 — pré-voo das saídas, preparo e publicação
# ---------------------------------------------------------------------------
# Nada é gravado antes de tudo ser conferido e preparado: o pré-voo lista todos
# os conflitos e para; o preparo escreve cada arquivo num temporário ao lado do
# destino; a publicação troca um a um por os.replace. Em 30/11/2026 uma
# execução sobrescreveu inventários editados à mão e os alvos do blackbox, as
# status pages e o grupo do hulk só voltaram porque o Prometheus os guardava.
DATA_GERADA = re.compile(r"^(# Gerado por IaC/bootstrap/bootstrap\.py em )\d{4}-\d{2}-\d{2}")
DATA_EXPORT = re.compile(r"(?m)^(Gerado em )\d{4}-\d{2}-\d{2}")


def sem_data(texto: str, padrao: re.Pattern = DATA_GERADA) -> str:
    """A data do cabeçalho muda a cada execução e não é configuração."""
    return padrao.sub(r"\1", texto, count=1)


def rel(caminho: Path) -> str:
    return str(caminho.relative_to(REPO)) if caminho.is_relative_to(REPO) else str(caminho)


def impressao(caminho: Path):
    """Estado do caminho sem seguir link: None (ausente), hash do conteúdo, ou
    tupla para link, não regular e ilegível — que nunca são sobrescritos."""
    try:
        if caminho.is_symlink():
            return ("link", os.readlink(caminho))
        if not caminho.exists():
            return None
        if not caminho.is_file():
            return ("não regular",)
        return sha256(caminho.read_bytes()).hexdigest()
    except OSError:
        return ("ilegível",)


def ler_texto(caminho: Path) -> str | None:
    try:
        return caminho.read_bytes().decode()
    except (OSError, UnicodeDecodeError):
        return None


def chave_publica() -> Path:
    return Path(f"{SSH_KEY}.pub")


def saidas() -> list[tuple[Path, int]]:
    """As seis saídas de configuração, na ordem de publicação."""
    caminhos = [(ANSIBLE / "inventories" / env / nome, 0o600) for env in ENVS
                for nome in ("hosts.ini", "group_vars/all/99-local.yml")]
    return caminhos + [(TERRAFORM / "terraform.tfvars", 0o600),
                       (REPO / ".githooks" / "secret-patterns.local.txt", 0o644)]


def caminho_vault(env: str) -> Path:
    return ANSIBLE / "inventories" / env / "group_vars" / "all" / "vault.yml"


def renderizar(resp: dict, ssh_pub: str | None) -> list[str | None]:
    """Texto de cada saída; o tfvars fica None enquanto não há chave pública."""
    textos = [t for env in ENVS for t in (render_hosts(env, resp), render_local_all(resp))]
    return textos + [render_tfvars(resp, {}, ssh_pub) if ssh_pub else None, render_patterns(resp)]


def ler_estado() -> tuple[dict | None, bool]:
    """(hashes, válido). Só caminhos das seis saídas e hashes SHA-256."""
    import json

    foto = impressao(STATE)
    if foto is None:
        return None, True
    if not isinstance(foto, str):
        return None, False
    try:
        dados = json.loads(STATE.read_bytes())
    except (OSError, ValueError):
        return None, False
    validos = {rel(p) for p, _ in saidas()}
    if not isinstance(dados, dict) or not all(
            k in validos and isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)
            for k, v in dados.items()):
        return None, False
    return dados, True


def classificar(caminho: Path, foto, desejado: str | None, anterior: str | None,
                hashes: dict | None, exemplo: bytes | None) -> str | None:
    """manter (já é o desejado), criar, atualizar (gerado antes pelo
    bootstrap) ou None (conflito: editado à mão ou não reconhecido)."""
    if foto is None:
        return "criar"
    if not isinstance(foto, str):
        return None
    texto = ler_texto(caminho)
    if texto is None:
        return None
    if desejado is not None and sem_data(texto) == sem_data(desejado):
        return "manter"
    if hashes is not None:
        if hashes.get(rel(caminho)) == foto:
            return "atualizar"
    elif anterior is not None and sem_data(texto) == sem_data(anterior):
        return "atualizar"
    # `make hooks` copia o exemplo antes do bootstrap: a cópia intacta de um
    # arquivo público não guarda nada a perder.
    if exemplo is not None and texto.encode() == exemplo:
        return "atualizar"
    return None


def ler_vault(destino: Path, senha: Path) -> str | None:
    r = subprocess.run(
        ["ansible-vault", "view", "--vault-password-file", str(senha), str(destino)],
        capture_output=True, text=True, cwd=ANSIBLE,
    )
    return r.stdout if r.returncode == 0 else None


# Temporário guarda segredo em claro (senha do vault, export): o sufixo tem
# regra própria no .gitignore, conferida no pré-voo, para um processo morto
# antes da limpeza não deixar o arquivo à mercê de um `git add -A`.
SUFIXO_TMP = ".bootstrap.tmp"


def temporario(destino: Path, temps: list[Path]) -> tuple[int, Path]:
    """Temporário exclusivo, 0600, no diretório do destino: o os.replace só é
    atômico dentro do mesmo sistema de arquivos."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, nome = tempfile.mkstemp(dir=destino.parent, prefix=f".{destino.name}.", suffix=SUFIXO_TMP)
    temps.append(Path(nome))
    return fd, Path(nome)


def preparar(destino: Path, conteudo: str, modo: int, temps: list[Path]) -> Path:
    fd, tmp = temporario(destino, temps)
    with os.fdopen(fd, "w") as fh:
        fh.write(conteudo)
    os.chmod(tmp, modo)
    return tmp


def cifrar(texto: str, destino: Path, senha: Path, temps: list[Path]) -> Path:
    """Cifra pelo stdin para um temporário: texto em claro nunca toca o disco.
    `--encrypt-vault-id default` é obrigatório: com cwd=ANSIBLE o ansible.cfg
    já declara `vault_password_file`, e somado à flag o ansible-vault enxerga
    dois vault-ids `default` e recusa cifrar."""
    fd, tmp = temporario(destino, temps)
    os.close(fd)
    r = subprocess.run(
        ["ansible-vault", "encrypt", "--vault-password-file", str(senha),
         "--encrypt-vault-id", "default", "--output", str(tmp)],
        input=texto, capture_output=True, text=True, cwd=ANSIBLE,
    )
    if r.returncode != 0:
        die(f"falha ao cifrar {rel(destino)} — nada foi gravado")
    os.chmod(tmp, 0o600)
    return tmp


def faltantes(existente: dict, conteudo: str, sobrescrever) -> dict:
    """Vault existente: só entra chave AUSENTE ou VAZIA nele. Valor preenchido
    nunca é tocado — rotação é decisão, não efeito colateral —, salvo o que
    `--senhas` trocou (`sobrescrever`). Ausente entra mesmo vazia: variável
    opcional precisa EXISTIR para o template (`{% if x %}` aborta em
    indefinida). Vazia só é trocada por valor."""
    import yaml

    desejado = yaml.safe_load(conteudo) or {}
    return {
        k: v for k, v in desejado.items()
        if isinstance(v, str) and (k not in existente or (v and existente[k] in (None, ""))
                                   or (k in sobrescrever and v != existente.get(k)))
    }


def preparar_vault(destino: Path, texto: str, faltam: dict, senha: Path,
                   temps: list[Path]) -> Path:
    for k, v in faltam.items():
        # Aspas simples de YAML, não yaml_valor: safe_dump de escalar fecha
        # com `...`, que no meio do arquivo encerra o documento.
        linha = f"{k}: '" + v.replace("'", "''") + "'"
        texto, n = re.subn(rf"(?m)^{re.escape(k)}:.*$", lambda _m: linha, texto)
        if n == 0:
            texto = texto.rstrip("\n") + "\n" + linha + "\n"
    return cifrar(texto, destino, senha, temps)


def completar_vault(destino: Path, existente: dict, conteudo: str, dry: bool,
                    sobrescrever: set[str] | frozenset = frozenset()) -> None:
    """Completa um vault existente e o troca no lugar (uso avulso; o main
    prepara e publica em fases)."""
    faltam = faltantes(existente, conteudo, sobrescrever)
    if not faltam:
        ok(f"{rel(destino)} já completo — nada a acrescentar")
        return
    if dry:
        info(f"[dry-run] completaria {rel(destino)}: {', '.join(sorted(faltam))}")
        return
    texto = ler_vault(destino, VAULT_PASS)
    if texto is None:
        die(f"não consegui abrir {rel(destino)} para completar")
    temps: list[Path] = []
    try:
        os.replace(preparar_vault(destino, texto, faltam, VAULT_PASS, temps), destino)
    finally:
        for tmp in temps:
            tmp.unlink(missing_ok=True)
    ok(f"{rel(destino)} completado: {', '.join(sorted(faltam))}")


def gerar_par(temps: list[Path]) -> Path:
    """Gera o par num diretório temporário 0700 ao lado do destino; a
    publicação é por criação exclusiva, porque clones diferentes podem
    compartilhar a mesma chave."""
    print(
        "\n  ⚠️ Chave SEM passphrase dá acesso root à frota inteira num arquivo.\n"
        "     Com passphrase, use ssh-agent para não digitar a cada play.\n"
    )
    com_passphrase = confirm("Proteger a chave com passphrase?", default=True)
    SSH_KEY.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    pasta = Path(tempfile.mkdtemp(dir=SSH_KEY.parent, prefix=".homelab-par.", suffix=".tmp"))
    temps.append(pasta)
    cmd = ["ssh-keygen", "-q", "-t", "ed25519", "-f", str(pasta / "k"), "-C", "homelab"]
    if not com_passphrase:
        cmd += ["-N", ""]
    # Sem capture_output: o ssh-keygen precisa do terminal para pedir a
    # passphrase, e capturar deixaria o prompt invisível.
    if subprocess.run(cmd).returncode != 0:
        die("ssh-keygen falhou — nada foi gravado")
    return pasta


def travar() -> int:
    """Uma execução por clone: duas intercaladas publicariam metade de cada."""
    import fcntl

    fd = os.open(REPO, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        die("outro bootstrap está em execução neste clone", hint="Espere ele terminar e rode de novo.")
    return fd


def executar(args: argparse.Namespace, temps: list[Path]) -> None:
    import json

    dry = args.dry_run
    preflight(dry)

    step("2. Respostas e conferência das saídas")
    foto_respostas = impressao(ANSWERS)
    if foto_respostas is not None and not isinstance(foto_respostas, str):
        die(f"{rel(ANSWERS)} não é arquivo regular — nada foi gravado")
    texto_antigo = ler_texto(ANSWERS) if foto_respostas else None
    if foto_respostas and texto_antigo is None:
        die(f"{rel(ANSWERS)} ilegível — nada foi gravado")
    if texto_antigo is None or args.reconfigure:
        anterior = None
        if texto_antigo is not None:
            import yaml

            try:
                anterior = yaml.safe_load(texto_antigo)
            except yaml.YAMLError:
                warn(f"{rel(ANSWERS)} não é YAML válido — o questionário não terá sugestões")
        texto_novo = perguntar_respostas(anterior if isinstance(anterior, dict) else None)
    else:
        ok(f"{rel(ANSWERS)} — reaproveitando (não repergunta)")
        texto_novo = texto_antigo
    resp = carregar_respostas(texto_novo)
    if not resp.get("ssh_user"):
        die(
            f"ssh_user ausente em {rel(ANSWERS)}",
            hint="Rode `make bootstrap ARGS=--reconfigure` para responder de novo.",
        )

    problemas: list[str] = []
    destinos = [p for p, _ in saidas()]
    vaults = [caminho_vault(env) for env in ENVS]
    fotos = {p: impressao(p) for p in [STATE, VAULT_PASS, CREDENTIALS, *vaults, *destinos]}

    for p in [ANSWERS, VAULT_PASS, STATE, CREDENTIALS, *vaults, *destinos]:
        if not gitignored(p):
            problemas.append(f"{rel(p)} — fora do .gitignore")
        elif not gitignored(p.parent / f".{p.name}.exemplo{SUFIXO_TMP}"):
            problemas.append(f"{rel(p)} — temporário *{SUFIXO_TMP} fora do .gitignore")
    if fotos[CREDENTIALS] is not None and not isinstance(fotos[CREDENTIALS], str):
        problemas.append(f"{rel(CREDENTIALS)} — não é arquivo regular")

    publica = chave_publica()
    foto_par = (impressao(SSH_KEY), impressao(publica))
    ssh_pub = None
    if all(isinstance(f, str) for f in foto_par):
        ssh_pub = publica.read_text().strip()
    elif any(f is not None for f in foto_par):
        problemas += [f"{rel(p)} — par SSH incompleto ou não regular"
                      for p, f in zip((SSH_KEY, publica), foto_par) if f is not None]

    senha = fotos[VAULT_PASS]
    # Link válido é lido através, nunca substituído: o arquivo para onde ele
    # aponta é o que o operador guarda.
    senha_ok = isinstance(senha, str) or (isinstance(senha, tuple) and senha[0] == "link"
                                          and VAULT_PASS.is_file())
    if senha is not None and not senha_ok:
        problemas.append(f"{rel(VAULT_PASS)} — link quebrado ou não é arquivo")
    existentes: dict[str, tuple[str, dict] | None] = {}
    for env, destino in zip(ENVS, vaults):
        existentes[env] = None
        if fotos[destino] is None:
            continue
        if not isinstance(fotos[destino], str):
            problemas.append(f"{rel(destino)} — não é arquivo regular")
        elif senha is None:
            problemas.append(f"{rel(destino)} — vault existe sem {rel(VAULT_PASS)}")
        elif senha_ok:
            import yaml

            texto = ler_vault(destino, VAULT_PASS)
            try:
                dados = yaml.safe_load(texto) if texto is not None else None
            except yaml.YAMLError:
                dados = None
            if not isinstance(dados, dict):
                problemas.append(f"{rel(destino)} — não abre com a senha atual")
            else:
                existentes[env] = (texto, dados)

    hashes, estado_ok = ler_estado()
    if not estado_ok:
        problemas.append(f"{rel(STATE)} — estado inválido ou ilegível")
    desejados = renderizar(resp, ssh_pub)
    anteriores: list[str | None] = [None] * len(destinos)
    if hashes is None and texto_antigo is not None:
        # Migração: sem estado, reconhece o que as respostas em disco geraram.
        try:
            anteriores = renderizar(respostas_de(texto_antigo), ssh_pub)
        except Exception:  # respostas antigas incompletas: nada a reconhecer
            pass
    exemplo_path = REPO / ".githooks" / "secret-patterns.local.txt.example"
    exemplo = exemplo_path.read_bytes() if isinstance(impressao(exemplo_path), str) else None
    acoes: dict[Path, str | None] = {}
    for i, p in enumerate(destinos):
        acoes[p] = classificar(p, fotos[p], desejados[i], anteriores[i], hashes,
                               exemplo if i == len(destinos) - 1 else None)
        if acoes[p] is None:
            problemas.append(f"{rel(p)} — editado fora do bootstrap ou não reconhecido")

    if problemas:
        print("\n  Conflitos encontrados no pré-voo:", file=sys.stderr)
        for linha in problemas:
            print(f"    - {linha}", file=sys.stderr)
        die("nada foi gravado",
            hint="Reconcilie conforme 'Como regenerar e reconciliar alterações locais' em IaC/bootstrap/README.md.")

    verbo = {"criar": "criaria", "atualizar": "atualizaria", "manter": "manteria"}
    if dry:
        info(f"[dry-run] {'gravaria' if texto_novo != texto_antigo else 'manteria'} {rel(ANSWERS)}")
        info(f"[dry-run] {'manteria' if senha else 'geraria'} senha do vault em {rel(VAULT_PASS)}")
        info(f"[dry-run] {'manteria' if ssh_pub else 'geraria'} par SSH em {SSH_KEY}")
        for env, destino in zip(ENVS, vaults):
            info(f"[dry-run] {'conferiria' if existentes[env] else 'cifraria'} {rel(destino)}")
        for p in destinos:
            info(f"[dry-run] {verbo[acoes[p]]} {rel(p)}")
        info("[dry-run] segredos e credenciais não são perguntados nem conferidos na simulação")
        return

    par_novo = None
    if ssh_pub is None:
        par_novo = gerar_par(temps)
        ssh_pub = (par_novo / "k.pub").read_text().strip()

    cache_opnsense: dict = {}
    conteudos: dict[str, tuple[str, set[str]]] = {}
    humanas_prod: list[tuple[str, str, str]] = []
    for env in ENVS:
        seg, humanas, trocadas = montar_segredos(existentes[env][1] if existentes[env] else None,
                                                 ssh_pub, resp["dominio"], cache_opnsense, resp,
                                                 args.senhas)
        # dev tem senhas próprias para o que isola ambiente (render_vault gera
        # outras a cada execução): trocar em prod não pode reescrevê-las em dev.
        if env == "dev":
            proprias = {k for k in POR_AMBIENTE if "password" in k}
            trocadas -= proprias | {f"{k}_hash" for k in proprias}
        else:
            humanas_prod = humanas
        conteudos[env] = (render_vault(env, resp, seg, ssh_pub), trocadas)

    # O export só é escrito onde não há outro diferente: uma rotação não pode
    # apagar a única cópia das senhas anteriores.
    export = render_credenciais(humanas_prod) if humanas_prod else None
    if export is not None and fotos[CREDENTIALS] is not None:
        atual = ler_texto(CREDENTIALS)
        if atual is None or sem_data(atual, DATA_EXPORT) != sem_data(export, DATA_EXPORT):
            die(f"{rel(CREDENTIALS)} mudaria com as senhas atuais — nada foi gravado",
                hint="Guarde o export anterior no gerenciador de senhas, retire-o do caminho e rode de novo.")
        export = None

    step("4. Gravando")
    plano: list[tuple[Path, Path]] = []  # (temporário, destino), na ordem de publicação
    if hashes is None and any(a == "atualizar" for a in acoes.values()):
        # Grava primeiro os hashes do que foi reconhecido: depois que as
        # respostas mudarem, o render anterior deixa de ser reconstruível e o
        # retry depende deles.
        previos = {rel(p): fotos[p] for p in destinos if acoes[p] in ("manter", "atualizar")}
        plano.append((preparar(STATE, json.dumps(previos, indent=2, sort_keys=True) + "\n",
                               0o600, temps), STATE))
    if texto_novo != texto_antigo:
        plano.append((preparar(ANSWERS, texto_novo, 0o600, temps), ANSWERS))
    senha_cifra = VAULT_PASS
    if senha is None:
        nova = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(40))
        senha_cifra = preparar(VAULT_PASS, nova + "\n", 0o600, temps)
        plano.append((senha_cifra, VAULT_PASS))
    for env, destino in zip(ENVS, vaults):
        conteudo, trocadas = conteudos[env]
        if existentes[env] is None:
            plano.append((cifrar(conteudo, destino, senha_cifra, temps), destino))
            continue
        texto, dados = existentes[env]
        faltam = faltantes(dados, conteudo, trocadas)
        if faltam:
            plano.append((preparar_vault(destino, texto, faltam, senha_cifra, temps), destino))
            info(f"{rel(destino)} será completado: {', '.join(sorted(faltam))}")
        else:
            ok(f"{rel(destino)} já completo — nada a acrescentar")
    finais = renderizar(resp, ssh_pub)
    estado = {}
    for (p, modo), texto in zip(saidas(), finais):
        if acoes[p] == "manter":
            estado[rel(p)] = fotos[p]
            ok(f"{rel(p)} já corresponde às respostas (preservado)")
        else:
            plano.append((preparar(p, texto, modo, temps), p))
            estado[rel(p)] = sha256(texto.encode()).hexdigest()
    if export is not None:
        plano.append((preparar(CREDENTIALS, export, 0o600, temps), CREDENTIALS))
    plano.append((preparar(STATE, json.dumps(estado, indent=2, sort_keys=True) + "\n", 0o600, temps),
                  STATE))

    esperado = dict(fotos)
    esperado[ANSWERS] = foto_respostas
    destino = None
    try:
        if par_novo is not None:
            # Criação exclusiva: os.link falha se o destino já existir.
            for origem, alvo in ((par_novo / "k", SSH_KEY), (par_novo / "k.pub", publica)):
                destino = alvo
                os.link(origem, alvo)
            ok(f"par SSH gerado em {SSH_KEY}")
        for tmp, destino in plano:
            # Revalida logo antes de trocar: o que mudou desde o pré-voo não é
            # sobrescrito.
            if impressao(destino) != esperado[destino]:
                die(f"{rel(destino)} mudou durante a execução — gravação interrompida",
                    hint="Repita o pré-voo: `make bootstrap ARGS=--dry-run`.")
            os.replace(tmp, destino)
            esperado[destino] = impressao(destino)
            ok(rel(destino))
    except OSError:
        die(f"falha ao gravar {rel(destino)} — gravação interrompida",
            hint="Repita o pré-voo com as mesmas respostas: `make bootstrap ARGS=--dry-run`.")
    if senha is None:
        warn("⚠️ Sem a senha do vault os vaults são IRRECUPERÁVEIS. Faça backup dela agora.")


# ---------------------------------------------------------------------------
def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="faz o pré-voo e mostra o que faria, sem gravar")
    p.add_argument("--reconfigure", action="store_true", help="repergunta e reescreve o arquivo de respostas")
    p.add_argument("--senhas", action="store_true",
                   help="repergunta as senhas de pessoa e os nomes de Wi-Fi (Enter mantém o atual)")
    args = p.parse_args()

    os.umask(0o077)
    print(_c("1", "\nbootstrap — pré-requisitos do IaC"))
    if args.dry_run:
        warn("dry-run: nada será escrito")

    trava = travar()
    temps: list[Path] = []

    def encerrar(sinal, _quadro):
        raise SystemExit(128 + sinal)

    # SIGTERM e SIGHUP passam pelo `finally` como o Ctrl-C: sem isso, o
    # processo morre com temporários de segredo no disco.
    import signal

    anteriores = {s: signal.signal(s, encerrar) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        executar(args, temps)
    finally:
        for tmp in temps:
            if tmp.is_dir() and not tmp.is_symlink():
                shutil.rmtree(tmp, ignore_errors=True)
            else:
                tmp.unlink(missing_ok=True)
        os.close(trava)
        for s, tratador in anteriores.items():
            signal.signal(s, tratador)
    if args.dry_run:
        return

    step("5. O que falta")
    print(
        f"""
  1. Importe {rel(CREDENTIALS)} no gerenciador de senhas e, conferida a
     guarda, apague o arquivo:  shred -u {rel(CREDENTIALS)}

  2. Faça backup de {rel(VAULT_PASS)}.
     Sem ela os vaults são irrecuperáveis, e não há segunda cópia.

  3. Instale a chave pública nos hosts, e confira:
       cd IaC/ansible && ansible -m ping all

  4. Valide o repositório:
       make check
"""
    )
    ok("bootstrap concluído")


if __name__ == "__main__":
    main()
