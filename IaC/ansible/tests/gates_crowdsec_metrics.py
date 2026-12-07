#!/usr/bin/env python3
"""Protege a coleta de métricas do CrowdSec no OPNsense.

O CrowdSec só grava em arquivo e na própria base: nada chega ao Loki nem ao Prometheus.
O `crowdsec_metrics.sh.j2` roda a cada minuto (cron, como root), conta os alertas LOCAIS
dos últimos 10 minutos e publica o número pelo coletor `textfile` do node_exporter, no
arquivo `crowdsec.prom`. O alerta `CrowdSecDetectou` lê essa métrica.

CAMADA 1 — o cron chama o script que o playbook instala, como root, a cada minuto, e o
  playbook tem as duas tasks (script e agendamento) com a tag `metricas`.
CAMADA 2 — o script EXECUTA, com um `cscli` falso (um shell script que imprime um JSON
  fixo), e a contagem tem de ser exata:
    - 2 alertas locais + 1 de CAPI              -> 2 (a lista de reputação não é detecção local);
    - alerta sem decisão (simulação)            -> conta como local;
    - `[]`                                      -> 0;
    - `null` (o `cscli` imprime isso sem alerta) -> 0;
    - `cscli` com saída não zero                -> o arquivo anterior fica intacto (a idade
      denuncia, e o `CrowdSecTextfileParado` avisa);
    - saída que não é JSON                      -> o arquivo anterior fica intacto;
    - `cscli` pendurado                         -> o script não espera além do teto.
  Cada caso tem controle negativo: o gate sabota o script (tira o filtro de origem, deixa de
  tratar `null`) e confere que o resultado errado aparece. Pula localmente, com aviso, se
  faltar `jq`; no CI falha.

Sai 0 só quando as duas passam.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import yaml
    from jinja2 import Environment, FileSystemLoader, StrictUndefined
except ImportError as exc:  # noqa: BLE001 — dependência ausente é erro claro
    sys.exit(f"dependência ausente: {exc}. Instale PyYAML e Jinja2.")

RAIZ = Path(__file__).resolve().parents[3]
ANSIBLE = RAIZ / "IaC" / "ansible"
TPL_DIR = ANSIBLE / "templates" / "network" / "opnsense"
COMMON = ANSIBLE / "inventories" / "_common" / "opnsense.yml"
FIXTURE = ANSIBLE / "tests" / "fixtures" / "opnsense.yml"
PLAYBOOK = ANSIBLE / "playbooks" / "network" / "01-opnsense-setup.yml"

TAREFA_SCRIPT = "Instalar o coletor de métricas do CrowdSec"
TAREFA_CRON = "Agendar a coleta de métricas do CrowdSec"
SCRIPT_DESTINO = "/usr/local/bin/crowdsec-metrics"

falhas = []


def checar(condicao, mensagem):
    if condicao:
        print(f"  OK {mensagem}")
    else:
        print(f"  FALHOU {mensagem}")
        falhas.append(mensagem)


def carregar_vars():
    dados = {}
    for caminho in (COMMON, FIXTURE):
        dados.update(yaml.safe_load(caminho.read_text(encoding="utf-8")))
    return dados


def render(nome, contexto):
    env = Environment(
        loader=FileSystemLoader(str(TPL_DIR)),
        undefined=StrictUndefined,
        trim_blocks=True,
        keep_trailing_newline=True,
    )
    return env.get_template(nome).render(**contexto)


def _tasks(playbook_path):
    docs = list(yaml.safe_load_all(playbook_path.read_text(encoding="utf-8")))
    saida = []
    for doc in docs:
        if not isinstance(doc, list):
            continue
        for play in doc:
            if not isinstance(play, dict):
                continue
            for chave in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                for task in play.get(chave) or []:
                    if isinstance(task, dict):
                        saida.append(task)
    return saida


# ---------------------------------------------------------------------------
def camada_1_cron(variaveis):
    print("== CAMADA 1: o cron chama o script instalado ==")
    tarefas = {t.get("name"): t for t in _tasks(PLAYBOOK)}
    for alvo in (TAREFA_SCRIPT, TAREFA_CRON):
        checar(alvo in tarefas, f"tarefa presente: {alvo!r}")
        tags = (tarefas.get(alvo) or {}).get("tags") or []
        tags = [tags] if isinstance(tags, str) else tags
        checar("metricas" in tags, f"{alvo!r} tem a tag metricas (tags: {tags})")

    dest = ((tarefas.get(TAREFA_SCRIPT) or {}).get("ansible.builtin.template") or {}).get("dest", "")
    checar(dest == SCRIPT_DESTINO, f"o playbook instala o script em {SCRIPT_DESTINO!r} (dest: {dest!r})")
    dest_cron = ((tarefas.get(TAREFA_CRON) or {}).get("ansible.builtin.template") or {}).get("dest", "")
    checar(dest_cron == "/usr/local/etc/cron.d/crowdsec-metrics",
           f"o agendamento vai para o drop-in do cron (dest: {dest_cron!r})")

    cron = render("crowdsec_metrics.cron.j2", variaveis)
    linhas = [ln for ln in cron.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    checar(len(linhas) == 1, f"o drop-in tem uma linha de job (achadas {len(linhas)})")
    if not linhas:
        return
    campos = linhas[0].split()
    # minuto hora dia mes semana quem comando — a coluna `who` existe no formato do /etc/crontab.
    checar(len(campos) >= 7, f"formato com coluna `who` (campos: {len(campos)})")
    if len(campos) >= 7:
        checar(campos[:5] == ["*", "*", "*", "*", "*"], f"roda a cada minuto (veio {campos[:5]})")
        checar(campos[5] == "root", f"roda como root (o cscli lê a credencial da LAPI) (veio {campos[5]!r})")
        checar(campos[6] == SCRIPT_DESTINO, f"o comando é o script instalado (veio {campos[6]!r})")


# ---------------------------------------------------------------------------
def camada_2_execucao(variaveis):
    print("\n== CAMADA 2: o script executa e conta só o alerta local ==")

    jq = shutil.which("jq")
    if jq is None:
        if os.environ.get("CI"):
            sys.exit("✗ jq ausente no CI — a camada de execução não pode ser pulada")
        print("  ! jq ausente — camada 2 pulada (localmente; no CI falha)")
        return

    def executar(saida_cscli, env_extra=None, mutar=None, previo=None):
        """Roda o script com um cscli falso; devolve (proc, conteúdo do .prom ou None).

        `mutar` recebe o texto já renderizado (com o diretório do textfile trocado pelo
        temporário) e devolve o texto sabotado, para os controles negativos."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            textfile = tmp / "textfile"
            textfile.mkdir()
            texto = render("crowdsec_metrics.sh.j2", {**variaveis, "opnsense_gateway_metrics_dir": str(textfile)})
            if mutar is not None:
                texto = mutar(texto)
            script = tmp / "crowdsec-metrics"
            script.write_text(texto, encoding="utf-8")
            if previo is not None:
                (textfile / "crowdsec.prom").write_text(previo, encoding="utf-8")
            falso = tmp / "cscli"
            # Sem `--limit 0` o cscli real corta em 50: o falso recusa e o arquivo não é escrito.
            falso.write_text('#!/bin/sh\ncase " $* " in *" --limit 0 "*) ;; *) exit 3;; esac\n'
                             f"{saida_cscli}\n", encoding="utf-8")
            falso.chmod(0o755)
            env = {**os.environ, "CSCLI": str(falso), "JQ": jq, **(env_extra or {})}
            proc = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True, check=False)
            alvo = textfile / "crowdsec.prom"
            return proc, (alvo.read_text(encoding="utf-8") if alvo.exists() else None)

    def valor(texto):
        achou = re.search(r'^opnsense_crowdsec_alertas_locais\{janela="10m"\} (\S+)$', texto or "", re.M)
        return achou.group(1) if achou else None

    def json_com(*decisoes_por_alerta):
        itens = []
        for decisoes in decisoes_por_alerta:
            itens.append('{"id": 1, "scenario": "teste/cenario", "decisions": ' + (
                "null" if decisoes is None else "[" + ",".join(
                    '{"origin": "%s", "type": "ban", "value": "192.0.2.1"}' % o for o in decisoes) + "]") + "}")
        return "[" + ",".join(itens) + "]"

    def cat(json_texto):
        return f"cat <<'EOF'\n{json_texto}\nEOF"

    # 2 locais (origens `crowdsec` e `cscli`) + 1 da lista da comunidade (CAPI) = 2.
    local_e_capi = cat(json_com(["crowdsec"], ["cscli"], ["CAPI"]))
    proc, texto = executar(local_e_capi)
    checar(proc.returncode == 0 and texto is not None,
           f"com JSON válido o script termina 0 e escreve o arquivo {proc.stderr.strip()[:120]}")
    checar(valor(texto) == "2", f"2 alertas locais + 1 de CAPI -> 2 (veio {valor(texto)})")
    if texto is not None:
        checar("# TYPE opnsense_crowdsec_alertas_locais gauge" in texto, "a métrica declara `# TYPE gauge`")
        checar("# HELP opnsense_crowdsec_alertas_locais " in texto, "a métrica declara `# HELP`")
        checar(re.search(r"^opnsense_crowdsec_metrics_generated_seconds \d+$", texto, re.M) is not None,
               "publica opnsense_crowdsec_metrics_generated_seconds (a idade do arquivo)")

    _, texto = executar(cat(json_com(["CAPI"], ["lists"])))
    checar(valor(texto) == "0", f"só CAPI e lists -> 0 (veio {valor(texto)})")
    _, texto = executar(cat(json_com(None)))
    checar(valor(texto) == "1", f"alerta com `decisions: null` (simulação) conta como local -> 1 (veio {valor(texto)})")
    _, texto = executar(cat(json_com([])))
    checar(valor(texto) == "1", f"alerta com `decisions: []` conta como local -> 1 (veio {valor(texto)})")
    _, texto = executar(cat(json_com(["CAPI", "crowdsec"])))
    checar(valor(texto) == "1", f"alerta com uma decisão local entre as de CAPI conta como local -> 1 (veio {valor(texto)})")
    _, texto = executar("echo '[]'")
    checar(valor(texto) == "0", f"`[]` -> 0 (veio {valor(texto)})")
    proc, texto = executar("echo null")
    checar(proc.returncode == 0 and valor(texto) == "0", f"`null` -> 0 (veio {valor(texto)})")

    anterior = 'opnsense_crowdsec_alertas_locais{janela="10m"} 7\n'
    for rotulo, saida in (("cscli com saída não zero", "echo '[]'; exit 3"),
                          ("saída que não é JSON", "echo 'nao e json'")):
        proc, texto = executar(saida, previo=anterior)
        checar(texto == anterior, f"{rotulo}: o arquivo anterior fica intacto (a idade denuncia)")
        checar(proc.returncode != 0, f"{rotulo}: o script sai com erro (veio {proc.returncode})")
    _, texto = executar("exit 3")
    checar(texto is None, "cscli falhando sem arquivo anterior: nada é escrito")

    inicio = time.monotonic()
    _, texto = executar("sleep 3\necho '[]'", env_extra={"CSCLI_TIMEOUT": "1"}, previo=anterior)
    decorrido = time.monotonic() - inicio
    checar(decorrido < 2.5, f"cscli pendurado: o script não espera além do teto ({decorrido:.1f} s)")
    checar(texto == anterior, "cscli pendurado: o arquivo anterior fica intacto")

    # --- controles negativos: o script sabotado tem de dar o resultado errado ---------------
    def sem_filtro(t):
        return t.replace('any(.origin != "CAPI" and .origin != "lists")', "any(true)")

    def sem_null(t):
        return t.replace("(. // [])", ".")

    base = render("crowdsec_metrics.sh.j2", {**variaveis, "opnsense_gateway_metrics_dir": "/x"})
    checar(sem_filtro(base) != base, "controle negativo: a sabotagem do filtro de origem alterou o script")
    checar(sem_null(base) != base, "controle negativo: a sabotagem do tratamento de null alterou o script")
    _, texto = executar(local_e_capi, mutar=sem_filtro)
    checar(valor(texto) == "3", f"controle negativo: sem o filtro de origem o resultado é 3, não 2 (veio {valor(texto)})")
    _, texto = executar("echo null", mutar=sem_null, previo=anterior)
    checar(valor(texto) != "0", f"controle negativo: sem tratar null o caso `null` não dá 0 (veio {valor(texto)})")


def main():
    variaveis = carregar_vars()
    camada_1_cron(variaveis)
    camada_2_execucao(variaveis)

    print()
    if falhas:
        print(f"  {len(falhas)} FALHA(S)")
        return 1
    print("  MÉTRICAS DO CROWDSEC OK (cron chama o script; a contagem separa alerta local de CAPI; "
          "falha do cscli não derruba o arquivo anterior)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
