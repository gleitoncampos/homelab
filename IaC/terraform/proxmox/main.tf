# ==============================================================================
# PROXMOX VE INFRASTRUCTURE PROVISIONING VIA TERRAFORM / OPENTOFU
# Nodes: <no-primario> (Node 1 - Core/Gateway) | <no-secundario> (Node 2 - NAS Storage & Worker)
# ==============================================================================
#
# ⚠️⚠️⚠️ LEIA O README ANTES DE RODAR `apply` NESTE DIRETÓRIO ⚠️⚠️⚠️
# Provisionamento do zero: todo convidado nasce daqui, num parque VAZIO. Não
# há adoção de convidado pré-existente nem runbook de `terraform import` — foi
# removido de propósito (decisão de 10/10/2026, no README).
# Se o nó de destino NÃO estiver vazio, pare: um `apply` ali cria convidado
# duplicado com o MESMO IP ESTÁTICO de um que já roda, e os dois disputam o
# endereço. A garantia é o `plan` dizer só `create` para cada recurso.
# ==============================================================================

# ------------------------------------------------------------------------------
# NÓ 1: <no-primario> (Primary Gateway & Swarm Manager)
# ------------------------------------------------------------------------------

# 1. VM 100 - OPNsense Firewall & Router Primary Gateway (no nó primário)
resource "proxmox_virtual_environment_vm" "opnsense" {
  node_name   = var.proxmox_node_primary
  provider    = proxmox.primary
  vm_id       = 100
  name        = "opnsense-firewall"
  description = "OPNsense Core Firewall & Gateway - Segmentação Multi-VLAN"

  # SEM `affinity`, de propósito (05/12/2026): `affinity: 0` nunca foi aplicado.
  # O PVE 9.2 só monta o `taskset` quando `$conf->{affinity}` é verdadeiro, e a
  # string "0" é falsa em Perl — a VM do start de 02/12 rodou nos 4 núcleos, sem fila
  # (PSI 0, run_delay ~0,1%). Prender de verdade ao núcleo 0 a poria junto do
  # CT 200 e do kvm. gates_cpu_pinning.py impede a volta da linha.
  cpu {
    cores = 1 # 1 vCPU (uma thread), livre para migrar entre os núcleos do host
    type  = "host"
  }

  # `floating` = `dedicated`: liga o dispositivo balloon só para o convidado
  # REPORTAR a memória em uso, sem nunca encolher a VM (mínimo = máximo — e
  # com passthrough PCI a RAM é toda travada no host de qualquer forma). Sem
  # ele (floating = 0) o painel do PVE e o pve-exporter mostram a visão do
  # host, que com passthrough é sempre 100%.
  #
  # ⚠️ NESTA VM não resolve: o vtballoon do FreeBSD não envia estatística
  # (conferido em 12/10/2026 — ballooninfo sem free_mem, painel segue ~100%).
  # Fica por ser inofensivo e por paridade com a VM 300, onde funciona. A
  # memória real do firewall vem do node_exporter do OPNsense.
  memory {
    dedicated = 4096 # 4GB RAM
    floating  = 4096
  }

  # As duas fases da OPNsense, agora por VARIÁVEL e não por edição do arquivo.
  #
  # Fase 1 (instalação via ISO), e SÓ ela, com o agente desligado:
  #   terraform apply -var opnsense_agent_enabled=false -target=...opnsense
  # Ninguém instalou o `os-qemu-guest-agent` dentro do FreeBSD ainda, e com
  # `agent.enabled = true` junto de `started = true` o apply fica preso
  # esperando um agente inexistente até o timeout.
  #
  # Fase 2 em diante: o default (true). Até 12/10/2026 o default era false e a
  # fase 2 passava `-var ...=true` — todo `plan` posterior sem o `-var`
  # (o do passo 8, por exemplo) desligava o agente de novo. O caso especial é
  # a criação, uma vez; o estado normal é o default.
  #
  # ⚠️ Antes disto o README mandava editar `agent.enabled` NESTE arquivo como
  # passo operacional. Editar fonte versionada para operar é o que o CLAUDE.md
  # existe para impedir: ou a edição era commitada, e a próxima instalação do
  # zero quebrava na fase 1, ou não era, e a divergência morria no apply
  # seguinte.
  agent {
    enabled = var.opnsense_agent_enabled
  }

  # Trunk para a bridge VLAN-aware do host (ver
  # ansible/templates/proxmox/proxmox_interfaces.j2: bridge-vlan-aware yes).
  #
  # ⚠️ NUNCA adicione `vlan_id` aqui de volta. Este é o BUG MAIS GRAVE deste
  # arquivo quando presente: com `vlan_id` setado, o Proxmox transforma a
  # porta virtual em modo ACCESS e remove (untag) toda tag 802.1Q antes de
  # entregar o frame ao guest. A OPNsense cria internamente subinterfaces
  # tagged (vtnet0_vlan10, vtnet0_vlan20, ...) sobre esta MESMA NIC virtual
  # para cada VLAN - se a tag já foi removida pelo Proxmox, essas
  # subinterfaces nunca recebem nenhum frame. O `terraform plan`/`apply` não
  # falha com `vlan_id` setado: a VM cria, sobe, faz boot normalmente. O que
  # quebra é a rede, minutos depois, silenciosamente, sem nenhum erro do
  # Terraform - por isso é fácil "corrigir de volta" por engano pensando que
  # faltava a VLAN de management. Não falta: a interface deve permanecer
  # trunk (sem vlan_id nenhum) para a OPNsense decidir o tagging.
  network_device {
    bridge = var.network_bridge
    model  = "virtio"
  }

  # scsihw (ex.: "virtio-scsi-single") é o CONTROLADOR SCSI da VM, não uma
  # interface de disco. O regex de validação do provider bpg/proxmox só
  # aceita interface no formato ide|sata|scsi|virtio seguido de número
  # (ex.: "scsi0"); "scsihw0" não casa com nenhum padrão válido. O
  # controlador vai no atributo `scsi_hardware`, no nível do recurso.
  scsi_hardware = "virtio-scsi-single"

  disk {
    datastore_id = var.vm_datastore_id
    size         = 32
    interface    = "scsi0"
    file_format  = "raw"
    ssd          = true
    discard      = "on"
  }

  operating_system {
    type = "other"
  }

  # ISO local, NUNCA no storage do NAS (ver comentário na VM 300 do OMV
  # abaixo sobre a dependência circular).
  cdrom {
    file_id   = proxmox_download_file.opnsense_iso.id
    interface = "ide3"
  }

  # Sem boot_order explícito, uma VM criada via API pode herdar um default
  # sem CD-ROM na ordem de boot e nunca bootar a ISO de instalação. Ordem:
  # tenta o disco (já instalado, em reboots futuros) antes da ISO.
  boot_order = ["scsi0", "ide3"]

  # Passthrough PCI (VT-d/IOMMU) da NIC física de WAN (enp5s0 no nó primário).
  # Pré-requisitos no host: IOMMU habilitado na BIOS + `intel_iommu=on` (ou
  # `amd_iommu=on`) na cmdline do kernel Proxmox, e a interface NÃO deve
  # aparecer no `bridge-ports` de nenhuma bridge (ver
  # ansible/templates/proxmox/proxmox_interfaces.j2: enp5s0 fica `inet
  # manual`, dedicada ao passthrough).
  #
  # Por PCI mapping, não por endereço: o PVE só aceita endereço cru do
  # root@pam, e quem aplica isto é o token. Os mappings (nome -> endereço do
  # host) são criados como root por ansible/playbooks/00-proxmox-api-token.yml,
  # a partir do hosts.ini; os nomes abaixo são o contrato com ele.
  hostpci {
    device  = "hostpci0"
    mapping = "opnsense-wan"
    pcie    = false
    rombar  = true
  }

  # hostpci1 = segunda WAN (CLARO), adicionada 29/08/2026.
  hostpci {
    device  = "hostpci1"
    mapping = "opnsense-wan2"
    pcie    = false
    rombar  = true
  }

  started = true

  # Ordem e tempo limite de desligamento (firewall: sobe primeiro e para por ÚLTIMO (ordem reversa no desligamento)). Sem isto o Proxmox espera
  # até 180 s por convidado — na queda de 14/10/2026 a bateria durou 2 min 31 s
  # e o nó primário morreu sem desligar. Quem para os convidados cedo é o NUT
  # (pvesh stopall com N s na bateria, 07-nut-ups.yml); o stopall respeita isto.
  startup {
    order      = 1
    down_delay = 45
  }

  # Deliberadamente SEM lifecycle.prevent_destroy aqui: diferente dos CTs
  # 200/201, o README não afirma que esta VM já existe fora do Terraform.
  # Ainda assim, rode `terraform plan` e confira o VMID real no cluster antes
  # do primeiro apply - se ela também já existir manualmente, importe-a
  # primeiro (mesmo procedimento usado para os CTs 200/201).

}

# ------------------------------------------------------------------------------
# Imagens de instalação — baixadas e verificadas pelo Terraform
# ------------------------------------------------------------------------------
# Antes destes dois recursos, o primeiro apply só funcionava se alguém tivesse
# rodado `pveam download` e enviado a ISO do OPNsense pela UI, em cada nó. Era
# pré-requisito manual não escrito em lugar nenhum: quem esquecia recebia um
# erro do provider sobre file_id inexistente, que não diz o que fazer.
#
# O storage `local` é POR NÓ no Proxmox: um template baixado só no primário não
# existe para o CT que nasce no secundário. São DOIS recursos, e não um
# `for_each` sobre os dois nós, porque `provider` não aceita valor derivado de
# `each` — e sem cluster cada nó fala por um provider diferente.
resource "proxmox_download_file" "lxc_template_primary" {
  provider = proxmox.primary

  node_name          = var.proxmox_node_primary
  content_type       = "vztmpl"
  datastore_id       = var.file_datastore_id
  url                = var.container_template_url
  checksum           = var.container_template_checksum
  checksum_algorithm = "sha512"

  # ⚠️ `overwrite_unmanaged = true` NÃO adota o arquivo que já existe: ele
  # APAGA e baixa de novo. É o que destrava o caso comum de já haver um
  # template no storage por um `pveam download` anterior (com `false`, o apply
  # falha por conflito de nome), mas o preço é real — um arquivo de mesmo nome
  # em uso por outro convidado é removido debaixo dele no primeiro apply.
  # Confira o conteúdo do datastore antes do primeiro apply em host povoado.
  overwrite           = false
  overwrite_unmanaged = true
}

resource "proxmox_download_file" "lxc_template_secondary" {
  provider = proxmox.secondary

  node_name           = var.proxmox_node_secondary
  content_type        = "vztmpl"
  datastore_id        = var.file_datastore_id
  url                 = var.container_template_url
  checksum            = var.container_template_checksum
  checksum_algorithm  = "sha512"
  overwrite           = false
  overwrite_unmanaged = true
}

# A ISO é publicada comprimida (.iso.bz2). O checksum declarado é o do arquivo
# COMPRIMIDO, que é o que o provider baixa e verifica antes de descomprimir.
resource "proxmox_download_file" "opnsense_iso" {
  node_name               = var.proxmox_node_primary
  provider                = proxmox.primary
  content_type            = "iso"
  datastore_id            = var.file_datastore_id
  url                     = var.opnsense_iso_url
  file_name               = var.opnsense_iso_file_name
  checksum                = var.opnsense_iso_checksum
  checksum_algorithm      = "sha256"
  decompression_algorithm = "bz2"
  overwrite               = false
  overwrite_unmanaged     = true
}

# 2. CT 200 - Docker Swarm Manager Node 01 (no nó primário)
resource "proxmox_virtual_environment_container" "docker_swarm_node01" {
  node_name = var.proxmox_node_primary
  provider  = proxmox.primary
  vm_id     = 200
  # PRIVILEGIADO: em CT não privilegiado o kernel recusa o IPVS ("Failed to
  # create a new service for vip ... operation not permitted") e o Swarm perde
  # routing mesh e VIP de serviço (13/10/2026). É a opção "Privileged" do script
  # de Docker do community-scripts (`var_unprivileged=0`). Trava em
  # IaC/ansible/tests/gates_swarm_ct.py.
  unprivileged = false

  initialization {
    hostname = "docker-swarm-node01"

    ip_config {
      ipv4 {
        address = var.docker_swarm_node01_ip
        gateway = var.swarm_gateway
      }
    }

    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  # `cores = 4` = todos os núcleos do host: o cpuset fica 0-3, ou seja, SEM pinning
  # (com 1 o CT ficava preso ao núcleo 0: PSI some 37% com o host ocioso). O teto é
  # `limit` (cpulimit): cota de 2 núcleos de tempo, em qualquer um dos 4. Não dá para
  # omitir `cores`: sem ele o PVE devolve `cpus` como string e o provider bpg falha
  # ao ler o CT (05/12/2026). Se o host mudar de 4 núcleos, ajustar o `cores`.
  # Medido em 60 s: PSI some/full 8%/6%, contra 11%/5% com `cores = 2`.
  cpu {
    cores = 4
    limit = 2
  }

  memory {
    dedicated = 6144 # 6GB RAM (30/12/2026: folga para paperless-ngx; plano D1)
    swap      = 2048 # 2GB Swap ZRAM
  }

  # SEM bloco `features`: em CT privilegiado o PVE só aceita QUALQUER feature
  # flag (nesting incluso) de root@pam ("changing feature flags for privileged
  # container is only allowed for root@pam") e quem aplica é o token — a
  # criação tomava 403 (13/10/2026). O `nesting=1` é gravado como root pelo
  # ansible/playbooks/00-proxmox-setup.yml (tag docker_ct), logo depois do
  # apply. Ver `ignore_changes` abaixo.

  network_interface {
    name    = "eth0"
    bridge  = var.network_bridge
    vlan_id = var.vlan_homelab
  }

  disk {
    datastore_id = var.vm_datastore_id
    size         = 64 # 64GB SSD Storage LVM-Thin
  }

  operating_system {
    template_file_id = proxmox_download_file.lxc_template_primary.id
    type             = "debian"
  }

  started = true

  # Ordem e tempo limite de desligamento (nó do Swarm). Sem isto o Proxmox espera
  # até 180 s por convidado — na queda de 14/10/2026 a bateria durou 2 min 31 s
  # e o nó primário morreu sem desligar. Quem para os convidados cedo é o NUT
  # (pvesh stopall com N s na bateria, 07-nut-ups.yml); o stopall respeita isto.
  startup {
    order      = 3
    down_delay = 30
  }

  # ⚠️ Este CT já existe em produção, criado por caminho MANUAL (não pelo
  # Terraform). `prevent_destroy` e `ignore_changes` só têm efeito - e só
  # fazem sentido - DEPOIS de rodar:
  #   terraform import proxmox_virtual_environment_container.docker_swarm_node01 <node>/200
  # Antes do import não existe state, então este bloco não protege nada: um
  # `apply` sem import antes tenta CRIAR o CTID 200 e colide com o que já
  # está rodando (ver aviso no topo do arquivo). `operating_system` entra em
  # ignore_changes porque o provider frequentemente reporta um valor
  # derivado após import que não bate 1:1 com o que foi digitado aqui,
  # gerando diff perpétuo sem nenhuma mudança real no CT.
  #
  # O share paperless do NAS entra como bind mount (mp0) e o hookscript que
  # espera por ele no pre-start, os dois pelo Ansible (12-nas-documentos-
  # galeria.yml), pelo mesmo motivo do CT 201: sem ignorar, o plan os tiraria.
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [operating_system, features, mount_point, hook_script_file_id] # features: keyctl é do Ansible
  }
}

# ------------------------------------------------------------------------------
# NÓ 2: <no-secundario> (NAS Storage & Swarm Worker Node)
# ------------------------------------------------------------------------------

# Imagem cloud-init do Debian 12 "genericcloud" para a VM do OMV. Baixada
# direto do storage de arquivo do nó secundário (var.file_datastore_id) - não do
# NAS_STORAGE (ver motivo no comentário do disco da VM 300 abaixo).
# file_name termina em ".img" (e não ".qcow2") de propósito: é o truque
# necessário para o Proxmox tratar o arquivo baixado como imagem de disco
# importável via disk.file_id, e não como uma ISO comum.
resource "proxmox_download_file" "debian_13_genericcloud" {
  node_name           = var.proxmox_node_secondary
  provider            = proxmox.secondary
  content_type        = "iso"
  datastore_id        = var.file_datastore_id
  url                 = var.omv_cloud_image_url
  file_name           = "debian-13-genericcloud-amd64.img"
  checksum            = var.omv_cloud_image_checksum
  checksum_algorithm  = var.omv_cloud_image_checksum_algorithm
  overwrite           = false
  overwrite_unmanaged = true
}

# 3. VM 300 - OpenMediaVault (OMV 7) NAS Storage Server (no nó secundário)
resource "proxmox_virtual_environment_vm" "omv_nas" {
  node_name   = var.proxmox_node_secondary
  provider    = proxmox.secondary
  vm_id       = 300
  name        = "openmediavault-nas"
  description = "OpenMediaVault NAS Storage Server (Samba, NFS, ZRAM, hdparm)"

  cpu {
    cores = 2
    type  = "host"
  }

  # `floating` = `dedicated`: balloon só para estatística, como na VM 100.
  memory {
    dedicated = 4096 # 4GB RAM
    floating  = 4096
  }

  # A imagem "genericcloud" do Debian NÃO traz o qemu-guest-agent (manifesto
  # oficial da imagem conferido em 12/10/2026; o comentário anterior afirmava
  # o contrário, e o apply esperou 18 min pelo agente). Quem o instala é o
  # 00-omv-setup.yml (passo 9). Até lá, o `timeout` curto faz criação e
  # refresh desistirem em 2 min com um aviso, em vez de 15.
  agent {
    enabled = true
    timeout = "2m"
  }

  network_device {
    bridge = var.network_bridge
    model  = "virtio"
    # VLAN homelab: aqui SIM é access/tagged de propósito (ao contrário do
    # trunk da OPNsense), a VM não cria subinterfaces internas por VLAN.
    vlan_id = var.vlan_homelab
  }

  scsi_hardware = "virtio-scsi-single"

  # ⚠️ q35 é REQUISITO do passthrough abaixo, não preferência. O chipset padrão
  # (i440fx) não expõe barramento PCIe ao convidado, e `pcie = true` num
  # i440fx é ignorado: a controladora entra como PCI legado, ou não entra.
  machine = "q35"

  # ----------------------------------------------------------------------------
  # Passthrough da controladora SATA - é por aqui que entram os discos do NAS
  # ----------------------------------------------------------------------------
  # ⚠️ Sem este bloco a VM sobe com o disco de sistema e MAIS NADA. Os discos de
  # dados do NAS não são virtuais: são físicos, atrás de uma controladora SATA
  # dedicada, e o convidado só os enxerga porque a controladora inteira é
  # entregue a ele. O `fstab` do OMV declara essas montagens com `nofail`, então
  # a ausência não trava o boot - ela some, e o NAS sobe vazio.
  #
  # Pré-requisitos no host, todos já cobertos por ansible/playbooks/00-proxmox-setup.yml:
  # IOMMU na cmdline do kernel (derivado do fabricante da CPU, `intel_iommu=on`
  # ou `amd_iommu=on`, mais `iommu=pt`) e o reboot que a flag exige. NÃO é
  # preciso carregar módulo do VFIO: o Proxmox faz o bind dinâmico no start da
  # VM a partir deste bloco - ver a nota longa no fim daquele playbook.
  #
  # `pcie = true` (e não `false` como no OPNsense): esta VM é q35 e a
  # controladora é PCIe. O OPNsense usa i440fx com uma NIC PCI, daí a diferença.
  # Por PCI mapping, pelo mesmo motivo do hostpci da VM 100.
  hostpci {
    device  = "hostpci0"
    mapping = "omv-hba"
    pcie    = true
  }

  disk {
    datastore_id = var.vm_datastore_id
    # Importa a imagem cloud baixada acima como disco de boot e redimensiona
    # para omv_disk_size. Substitui o antigo boot via ISO (que não tinha
    # boot_order nem IP determinístico).
    file_id     = proxmox_download_file.debian_13_genericcloud.id
    interface   = "scsi0"
    size        = var.omv_disk_size
    file_format = "raw"
    ssd         = true
    discard     = "on"
  }

  # cloud-init: datastore que guarda o drive de configuração (ide2, padrão
  # do provider) e o IP estático - é a ÚNICA rota pela qual
  # ansible/playbooks/00-omv-setup.yml consegue alcançar esta máquina depois
  # do primeiro boot.
  initialization {
    datastore_id = var.vm_datastore_id

    ip_config {
      ipv4 {
        address = var.omv_nas_ip
        gateway = var.swarm_gateway
      }
    }

    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  operating_system {
    type = "l26"
  }

  # A imagem genericcloud do Debian sobe com `console=ttyS0` no kernel. Sem
  # porta serial, o serial-getty@ttyS0 falha e reinicia a cada 10 s para
  # sempre (1.256 reinícios em 12/10/2026). De quebra, `qm terminal 300` vira
  # console de emergência quando o SSH cair.
  serial_device {
    device = "socket"
  }

  # Sem cdrom/ide3 aqui: diferente da OPNsense, esta VM não instala a partir
  # de ISO, então não há CD-ROM na cadeia de boot. O disco importado
  # (scsi0) já vem particionado e pronto.
  boot_order = ["scsi0"]

  started = true

  # Ordem e tempo limite de desligamento (NAS: único convidado do nó secundário, pode usar mais tempo). Sem isto o Proxmox espera
  # até 180 s por convidado — na queda de 14/10/2026 a bateria durou 2 min 31 s
  # e o nó primário morreu sem desligar. Quem para os convidados cedo é o NUT
  # (pvesh stopall com N s na bateria, 07-nut-ups.yml); o stopall respeita isto.
  startup {
    order      = 2
    down_delay = 60
  }

  # ⚠️ Decisão de 25/08/2026: esta VM é para ser RECRIADA, não importada. O
  # VMID 300 e o nome daqui são portanto o ALVO, e divergem de propósito da VM
  # que roda hoje no nó secundário - que tem outro VMID e outro nome. Não
  # "corrija" estes dois campos para bater com a produção: fazê-lo transformaria
  # uma recriação limpa numa adoção pela metade.
  #
  # ⚠️ O que a recriação destrói e o que ela preserva, e a diferença importa:
  # os discos de DADOS são físicos, entram pelo hostpci acima e sobrevivem
  # intactos. O disco de SISTEMA é virtual e é perdido - e com ele vai o
  # /etc/openmediavault/config.xml, que é onde vivem usuários, pastas
  # compartilhadas, exports e a associação entre cada UUID de filesystem e seu
  # ponto de montagem. Numa OMV recém-instalada os discos de dados existem no
  # `lsblk` e NÃO estão montados sob /srv/dev-disk-by-uuid-*, que é justamente o
  # recorte de que ansible/tasks/mergerfs_pools.yml depende para eleger as
  # branches dos pools. Ver .local/docs/TODO-E-ROADMAP.md §1.1.12.
}

# 4. CT 201 - Docker Swarm Worker Node 02 (no nó secundário)
resource "proxmox_virtual_environment_container" "docker_swarm_node02" {
  node_name = var.proxmox_node_secondary
  provider  = proxmox.secondary
  vm_id     = 201
  # PRIVILEGIADO: em CT não privilegiado o kernel recusa o IPVS ("Failed to
  # create a new service for vip ... operation not permitted") e o Swarm perde
  # routing mesh e VIP de serviço (13/10/2026). É a opção "Privileged" do script
  # de Docker do community-scripts (`var_unprivileged=0`). Trava em
  # IaC/ansible/tests/gates_swarm_ct.py.
  unprivileged = false

  initialization {
    hostname = "docker-swarm-node02"

    ip_config {
      ipv4 {
        address = var.docker_swarm_node02_ip
        gateway = var.swarm_gateway
      }
    }

    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  # 30/12/2026: Noodle Gallery (servidor + ML) pede 4 cores. `cores = 4` = todos os
  # núcleos do N100 (cpuset 0-3, sem pinning), como no CT 200; `limit = 3` deixa um
  # núcleo de tempo para o host e os demais guests do nó (plano D1).
  cpu {
    cores = 4
    limit = 3
  }

  memory {
    # 31/12/2026: 12 GB para a stack vision (Orca, Hermes, Muse; plano de 25/12) somada à
    # Noodle Gallery (30/12/2026: pede 6 mínimo, 8 recomendado; plano D1). Limite, não reserva.
    dedicated = 12288 # 12GB RAM
    swap      = 2048  # 2GB Swap ZRAM
  }

  # SEM bloco `features`: em CT privilegiado o PVE só aceita QUALQUER feature
  # flag (nesting incluso) de root@pam ("changing feature flags for privileged
  # container is only allowed for root@pam") e quem aplica é o token — a
  # criação tomava 403 (13/10/2026). O `nesting=1` é gravado como root pelo
  # ansible/playbooks/00-proxmox-setup.yml (tag docker_ct), logo depois do
  # apply. Ver `ignore_changes` abaixo.

  network_interface {
    name    = "eth0"
    bridge  = var.network_bridge
    vlan_id = var.vlan_homelab
  }

  disk {
    datastore_id = var.vm_datastore_id
    # 48 e não 64 como o CT 200: o thin pool do nó secundário tem ~54 GB e
    # hospeda também o CT 210 e a VM 300. Com 64 aqui eram 160 GB alocados
    # num pool de 54 (12/10/2026) — cheio, todos os guests do nó travam em I/O.
    # 32 -> 48 em 30/12/2026 para as imagens da galeria (plano D1); o espaço real
    # usado é o que pesa no thin pool: vigiar o alerta de disco do `local-lvm`.
    # Disco de CT só cresce: voltar para 32 exige recriar o CT.
    size = 48 # 48GB SSD Storage LVM-Thin
  }

  operating_system {
    template_file_id = proxmox_download_file.lxc_template_secondary.id
    type             = "debian"
  }

  started = true

  # Ordem e tempo limite de desligamento (nó do Swarm). Sem isto o Proxmox espera
  # até 180 s por convidado — na queda de 14/10/2026 a bateria durou 2 min 31 s
  # e o nó primário morreu sem desligar. Quem para os convidados cedo é o NUT
  # (pvesh stopall com N s na bateria, 07-nut-ups.yml); o stopall respeita isto.
  startup {
    order      = 3
    down_delay = 30
  }

  # Mesmo caso do CT 200: só vale depois de
  #   terraform import proxmox_virtual_environment_container.docker_swarm_node02 <node>/201
  #
  # A fila do NAS entra como bind mount (mp0) e o hookscript que espera por ela
  # no pre-start, os dois pelo Ansible (11-metube-nas.yml): o token não é
  # root@pam e não cria bind mount nem hookscript. Sem ignorar, o plan tiraria
  # os dois.
  lifecycle {
    prevent_destroy = true
    ignore_changes  = [operating_system, features, mount_point, hook_script_file_id] # features: keyctl é do Ansible
  }
}

# ------------------------------------------------------------------------------
# CT 210 - Nó de DESENVOLVIMENTO (não faz parte do Swarm de produção)
# ------------------------------------------------------------------------------
#
# Fica no nó secundário (mesmo nó do CT 201) para não competir com a OPNsense por
# CPU no nó primário. É um CT NOVO: diferente de 200/201, não há colisão de VMID
# esperada, então este recurso pode ser criado normalmente por um `apply`
# (desde que o VMID 210 esteja de fato livre no cluster - confirme com
# `pvesh get /cluster/resources` antes do primeiro apply, mesma cautela).
resource "proxmox_virtual_environment_container" "docker_dev_node" {
  node_name = var.proxmox_node_secondary
  provider  = proxmox.secondary
  vm_id     = 210

  # Privilegiado, EXATAMENTE como os CTs de produção (200/201). Paridade de
  # guest é o ponto inteiro do split prod/dev: testar num tipo de CT e promover
  # para outro invalidaria o teste - o comportamento do Docker/overlay/IPVS
  # muda entre os dois (13/10/2026: não privilegiado recusa IPVS).
  unprivileged = false

  initialization {
    hostname = "docker-swarm-dev-node"

    ip_config {
      ipv4 {
        # .20 em diante é a faixa dev: .10-.19 fica reservada para infra de
        # produção na VLAN homelab (ver variables.tf).
        address = var.dev_node_ip
        gateway = var.swarm_gateway
      }
    }

    # ⚠️ Em LXC, `initialization.user_account.keys` só escreve a chave em
    # /root/.ssh/authorized_keys - NÃO cria o usuário "nuvidio" que
    # ansible/inventories/prod/hosts.ini usa com `become` via sudo. Quem cria
    # esse usuário é ansible/playbooks/00-node-bootstrap.yml (responsabilidade
    # de outro agente/PR; NÃO recriado aqui), que roda como root via esta
    # mesma chave e provisiona o usuário de automação antes de qualquer outro
    # playbook assumir `ansible_user=nuvidio`.
    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  cpu {
    cores = var.dev_node_cores # 2 cores (prod: 4)
  }

  memory {
    dedicated = var.dev_node_memory # 2048MB (prod: 8192MB)
    swap      = var.dev_node_swap
  }

  # nesting + keyctl são obrigatórios para o Docker Engine (e o Swarm)
  # funcionarem dentro de um LXC unprivileged - mas "funciona" aqui quer
  # dizer "funcional, porém frágil": a rede overlay do Swarm depende dos
  # módulos overlay, ip_vs e vxlan carregados no KERNEL DO HOST (LXC
  # compartilha kernel, não pode carregar módulo próprio), e o perfil
  # AppArmor padrão do LXC unprivileged tem arestas conhecidas com
  # namespaces de rede/mount que o dockerd cria em runtime. Isso já é
  # verdade para os CTs de produção (200/201); o dev node herda a mesma
  # fragilidade de propósito, pela regra de paridade de guest acima.
  # SEM bloco `features`, pelo mesmo motivo dos CTs 200/201: em CT
  # privilegiado só root@pam define feature; o nesting vem do Ansible.

  network_interface {
    name   = "eth0"
    bridge = var.network_bridge
    # Mesma VLAN homelab dos CTs de produção - de propósito, NÃO há uma VLAN
    # dedicada para dev. Criar uma 7ª VLAN exigiria reconfigurar o
    # config.xml da OPNsense (interfaces, DHCP, regras), que é o playbook
    # potencialmente mais destrutivo deste repositório - o risco de um erro
    # de sintaxe ali derrubar TODAS as VLANs (incluindo a de produção) supera
    # o ganho de isolamento de rede de um nó dev. O isolamento real vem de
    # uma regra de FIREWALL na própria VLAN homelab (configurada na
    # OPNsense, fora do escopo deste diretório Terraform) bloqueando
    # var.dev_node_ip contra a faixa .10-.11 (nós de produção) nas portas do
    # Swarm: 2377/tcp (cluster management), 7946/tcp+udp (gossip) e
    # 4789/udp (VXLAN overlay) - assim o dev node nunca consegue conversar
    # com o Swarm real mesmo estando na mesma VLAN/L2.
    vlan_id = var.vlan_homelab
  }

  disk {
    datastore_id = var.vm_datastore_id
    size         = var.dev_node_disk_size # 16GB (prod: 64/32GB)
  }

  operating_system {
    # Mesmo template dos CTs de produção - paridade de guest, de novo.
    template_file_id = proxmox_download_file.lxc_template_secondary.id
    type             = "debian"
  }

  started = true

  # Ordem e tempo limite de desligamento (nó de dev). Sem isto o Proxmox espera
  # até 180 s por convidado — na queda de 14/10/2026 a bateria durou 2 min 31 s
  # e o nó primário morreu sem desligar. Quem para os convidados cedo é o NUT
  # (pvesh stopall com N s na bateria, 07-nut-ups.yml); o stopall respeita isto.
  startup {
    order      = 3
    down_delay = 30
  }

  # ⚠️ Sem isto, TODO `terraform apply` religa o nó dev mesmo que alguém o
  # tenha desligado de propósito por não estar em uso (é um nó de dev, fica
  # desligado fora de janelas de teste). `started` fica fora do controle do
  # Terraform depois do primeiro apply.
  lifecycle {
    ignore_changes = [started, features] # features: keyctl é do Ansible
  }
}

# ------------------------------------------------------------------------------
# CT do Orca: servidor headless do Orca
# ------------------------------------------------------------------------------
#
# Fica no nó secundário, como o CT 210. CT NOVO: sem colisão de VMID esperada
# (confirme com `pvesh get /cluster/resources` antes do primeiro apply).
# Repo público: VMID e hostname reais só no terraform.tfvars (orca_vm_id,
# orca_hostname), iguais a orca_vmid/orca_hostname do group_vars/orca/99-local.yml.
# Diferente de 200/201/210, é NÃO privilegiado: roda Docker (agentes do Orca),
# mas não Swarm, então não há motivo para paridade de guest com o Swarm.
resource "proxmox_virtual_environment_container" "orca_node" {
  node_name = var.proxmox_node_secondary
  provider  = proxmox.secondary
  vm_id     = var.orca_vm_id

  unprivileged = true

  initialization {
    hostname = var.orca_hostname

    ip_config {
      ipv4 {
        address = var.orca_node_ip
        gateway = var.swarm_gateway
      }
    }

    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  cpu {
    cores = var.orca_node_cores
  }

  memory {
    dedicated = var.orca_node_memory
    swap      = var.orca_node_swap
  }

  # SEM bloco `features`: em CT não privilegiado o PVE só aceita `nesting`
  # vindo do token, e o keyctl daria 403 na criação. nesting=1,keyctl=1 (sem
  # fuse: o spike provou que não precisa) são gravados como root pelo
  # 00-proxmox-setup (`--tags docker_ct`, logo depois do apply), como nos CTs
  # 200/201/210.

  network_interface {
    name    = "eth0"
    bridge  = var.network_bridge
    vlan_id = var.vlan_homelab
  }

  disk {
    datastore_id = var.vm_datastore_id
    size         = var.orca_node_disk_size
  }

  operating_system {
    template_file_id = proxmox_download_file.lxc_template_secondary.id
    type             = "debian"
  }

  started = true

  # Mesma ordem/tempo de desligamento dos CTs do nó secundário (ver CT 210).
  startup {
    order      = 3
    down_delay = 30
  }

  # O share homelab-local entra como bind mount (mp0) e o hookscript que espera
  # por ele no pre-start, os dois pelo Ansible (09-orca-host.yml, play do nó):
  # o token não é root@pam e não cria bind mount nem hookscript. Sem ignorar, o
  # plan tentaria tirar os dois (o provider lê o hookscript do CT desde a 0.9x).
  lifecycle {
    ignore_changes = [mount_point, hook_script_file_id, features] # features: do Ansible (docker_ct)
  }
}

# ------------------------------------------------------------------------------
# CT da mídia: Docker comum (sem Swarm) com as stacks de mídia
# ------------------------------------------------------------------------------
#
# No nó secundário, como o CT do Orca. CT NOVO: confirme o VMID com `pvesh get
# /cluster/resources` antes do primeiro apply. Repo público: VMID e hostname
# reais só no terraform.tfvars (midia_vm_id, midia_hostname), iguais a
# midia_vmid/midia_hostname do group_vars/midia/99-local.yml.
# Não privilegiado e fora do Swarm: o Swarm recusa `devices:` (iGPU do
# Jellyfin e do Tdarr) e `network_mode: service:` (qBittorrent atrás do
# Gluetun). As stacks sobem pelo Portainer central, via Agent no CT.
resource "proxmox_virtual_environment_container" "midia_node" {
  node_name = var.proxmox_node_secondary
  provider  = proxmox.secondary
  vm_id     = var.midia_vm_id

  unprivileged = true

  initialization {
    hostname = var.midia_hostname

    ip_config {
      ipv4 {
        address = var.midia_node_ip
        gateway = var.swarm_gateway
      }
    }

    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  cpu {
    cores = var.midia_node_cores
  }

  memory {
    dedicated = var.midia_node_memory
    swap      = var.midia_node_swap
  }

  # SEM bloco `features`, como o CT do Orca: nesting=1,keyctl=1 são gravados
  # como root pelo 00-proxmox-setup (`--tags docker_ct`) logo depois do apply.

  network_interface {
    name    = "eth0"
    bridge  = var.network_bridge
    vlan_id = var.vlan_homelab
  }

  # Só SO, Docker e /srv/containers (config dos apps). Acervo e downloads
  # ficam no share do NAS (mp0 em /data).
  disk {
    datastore_id = var.vm_datastore_id
    size         = var.midia_node_disk_size
  }

  operating_system {
    template_file_id = proxmox_download_file.lxc_template_secondary.id
    type             = "debian"
  }

  started = true

  # Mesma ordem/tempo de desligamento dos CTs do nó secundário (ver CT 210).
  startup {
    order      = 3
    down_delay = 30
  }

  # Pelo Ansible (14-midia.yml, play do nó), como root: o share midia (mp0), o
  # hookscript que espera por ele e os dispositivos (dev0 = iGPU, dev1 =
  # /dev/net/tun). O token não é root@pam e não cria bind mount, hookscript
  # nem passthrough de dispositivo; sem ignorar, o plan tentaria tirá-los.
  lifecycle {
    ignore_changes = [mount_point, hook_script_file_id, device_passthrough, features] # features: do Ansible (docker_ct)
  }
}

# ------------------------------------------------------------------------------
# CT do Hermes: CT descartável do Hermes Agent, sem Docker, sem bind mount
# ------------------------------------------------------------------------------
#
# Irmão do CT do Orca, no nó secundário. CT NOVO: confirme o VMID com `pvesh get
# /cluster/resources` antes do primeiro apply. Repo público: VMID e hostname
# reais só no terraform.tfvars (hermes_vm_id, hermes_hostname).
resource "proxmox_virtual_environment_container" "hermes_node" {
  node_name = var.proxmox_node_secondary
  provider  = proxmox.secondary
  vm_id     = var.hermes_vm_id

  unprivileged = true

  initialization {
    hostname = var.hermes_hostname

    ip_config {
      ipv4 {
        address = var.hermes_node_ip
        gateway = var.swarm_gateway
      }
    }

    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  cpu {
    cores = var.hermes_node_cores
  }

  memory {
    dedicated = var.hermes_node_memory
    swap      = var.hermes_node_swap
  }

  # O systemd do Debian 13 em CT não privilegiado precisa de nesting, e o token
  # aceita `nesting` nesse tipo de CT. Sem keyctl: não há Docker.
  features {
    nesting = true
  }

  network_interface {
    name    = "eth0"
    bridge  = var.network_bridge
    vlan_id = var.vlan_homelab
  }

  disk {
    datastore_id = var.vm_datastore_id
    size         = var.hermes_node_disk_size
  }

  operating_system {
    template_file_id = proxmox_download_file.lxc_template_secondary.id
    type             = "debian"
  }

  started = true

  # Mesma ordem/tempo de desligamento dos CTs do nó secundário (ver CT 210).
  startup {
    order      = 3
    down_delay = 30
  }

  # `started` fora do controle do Terraform depois do primeiro apply: um apply
  # não religa o CT que alguém desligou de propósito.
  lifecycle {
    ignore_changes = [started]
  }
}

# ------------------------------------------------------------------------------
# CT da agenda do segundo-cerebro-feeder (scf-agenda)
# ------------------------------------------------------------------------------
# Não crítico: vai para o nó secundário. Nasce da imagem OCI da fábrica
# (`ghcr.io/gleitoncampos/scf-agenda`, systemd como PID 1, dockerd e cron),
# baixada pelo próprio PVE (`oci-registry-pull`) para o storage de arquivos.
# Trocar a tag RECRIA o CT (rootfs, logins do Claude e estado): o SO é
# atualizado no lugar pelo 13-scf-agenda.yml (tag `atualizar`); imagem nova só
# na troca de base.
#
# ⚠️ O provider e a API do PVE só aceitam `<repo>:<tag>`: o pull vai pela tag,
# sem o digest, e o `terraform_data.scf_agenda_digest` confere no nó, antes de
# o CT nascer, que o arquivo baixado é o do digest fixado. Digest novo com a
# mesma tag não baixa de novo: a conferência falha e pede a tag nova.
resource "proxmox_oci_image" "scf_agenda" {
  provider = proxmox.secondary

  node_name    = var.proxmox_node_secondary
  datastore_id = var.file_datastore_id
  reference    = replace(var.scf_agenda_imagem, "/@sha256:[0-9a-f]{64}$/", "")
}

# Conferência do digest depois do pull: roda `conferir-digest-oci.sh` no nó
# secundário por ssh (mesmo usuário do provider). Divergência falha o apply e
# o CT, que depende deste recurso, não é criado.
resource "terraform_data" "scf_agenda_digest" {
  triggers_replace = [proxmox_oci_image.scf_agenda.id, var.scf_agenda_imagem]

  input = {
    no     = regex("^https?://([^:/]+)", var.proxmox_api_url_secondary)[0]
    volid  = proxmox_oci_image.scf_agenda.id
    imagem = var.scf_agenda_imagem
  }

  provisioner "local-exec" {
    command = "ssh -o BatchMode=yes \"$USUARIO@$NO\" bash -s -- \"$VOLID\" \"$IMAGEM\" < \"$SCRIPT\""
    environment = {
      USUARIO = var.proxmox_ssh_username
      NO      = self.input.no
      VOLID   = self.input.volid
      IMAGEM  = self.input.imagem
      SCRIPT  = "${path.module}/conferir-digest-oci.sh"
    }
  }
}

resource "proxmox_virtual_environment_container" "scf_agenda" {
  node_name = var.proxmox_node_secondary
  provider  = proxmox.secondary
  vm_id     = var.scf_agenda_vm_id

  # Só nasce depois da conferência do digest da imagem.
  depends_on = [terraform_data.scf_agenda_digest]

  unprivileged = true

  initialization {
    hostname = var.scf_agenda_hostname

    ip_config {
      ipv4 {
        address = var.scf_agenda_node_ip
        gateway = var.swarm_gateway
      }
    }

    dns {
      domain  = var.guest_search_domain
      servers = [var.swarm_gateway]
    }

    user_account {
      keys = [var.ssh_public_key]
    }
  }

  cpu {
    cores = var.scf_agenda_cores
  }

  memory {
    dedicated = var.scf_agenda_memory
    swap      = var.scf_agenda_swap
  }

  network_interface {
    name    = "eth0"
    bridge  = var.network_bridge
    vlan_id = var.vlan_homelab
  }

  disk {
    datastore_id = var.vm_datastore_id
    size         = var.scf_agenda_disk_size
  }

  operating_system {
    template_file_id = proxmox_oci_image.scf_agenda.id
    type             = "debian"
  }

  started = true

  # Mesma ordem/tempo de desligamento dos CTs do nó secundário (ver CT 210).
  startup {
    order      = 3
    down_delay = 30
  }

  # mp0/mp1/mp2 e hookscript: do 13-scf-agenda.yml (shares do NAS montados no nó).
  # features (nesting+keyctl, para o dockerd): do 00-proxmox-setup --tags
  # docker_ct, como no CT do Orca. `started`: um apply não religa o CT que
  # alguém desligou de propósito. `environment_variables`: o PVE copia o ENV
  # da imagem OCI para a config do CT (PATH, CLAUDE_CODE_VERSION); sem isto,
  # todo plan quer apagá-las.
  lifecycle {
    ignore_changes = [mount_point, hook_script_file_id, features, started, environment_variables]
  }
}
