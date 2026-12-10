# Atualizacoes completas do Linux BR Desktop

A edicao desktop verifica o repositorio assinado a cada seis horas. A tela Configuracoes > Atualizacoes mostra a versao instalada, o resultado da ultima verificacao e o controle de instalacao automatica.

O botao Verificar e atualizar autentica o administrador, atualiza os indices e instala a edicao inteira em uma unica transacao APT. O metapacote, a identificacao da versao e os componentes instalados do Linux BR precisam corresponder a mesma revisao. A origem deve ser LinuxBR, com assinatura confiavel. Downgrades e remocoes nao sao permitidos por esse fluxo.

Antes da instalacao, as condicoes de energia, rede e espaco sao verificadas. Em Btrfs, um snapshot somente de leitura do subvolume raiz e criado como irmao da raiz, em linuxbr-recovery. O subvolume pessoal separado nao e substituido. Outros sistemas de arquivos precisam de Timeshift configurado e do hook de recuperacao do APT. A restauracao exige o ambiente de recuperacao; nao e executada automaticamente.

Nao ha reinicio automatico. Uma falha preserva o ponto de recuperacao e os registros. O estado fica em /var/lib/linuxbr/release-update/status.json, a ultima instalacao em last-installation.json e os detalhes em installation.log. O servico e linuxbr-release-update.service e o temporizador e linuxbr-release-update.timer.

A opcao Instalar novas versoes automaticamente pode ser alterada com autenticacao administrativa. As atualizacoes de aplicativos continuam acessiveis pela Loja.

O canal preview publica versoes de desenvolvimento. A chave publica acompanha o sistema. A chave privada permanece no publicador remoto, fora da hospedagem compartilhada. O publicador renova os metadados a cada 12 horas e os envia por SSH; os clientes recusam metadados vencidos apos 14 dias. O endpoint PHP apenas serve os tres arquivos assinados de Release, sem acesso a chaves privadas.

O snapshot Btrfs conserva a instalacao automatica pausada para o sistema restaurado. A politica do sistema em uso nao e alterada. Depois de recuperar, o administrador revisa a versao e decide quando reativar as atualizacoes nas Configuracoes.
