# Linux BR 1.3 — Planejamento

Status: requisitos registrados para implementação na versão 1.3.
Registro: 11/12/2026.

## Gerenciador de Tarefas

Reformular o aplicativo para ficar mais próximo do Gerenciador de Tarefas do Windows, com interface mais limpa, navegação clara e quatro abas: Processos, Desempenho, Inicialização e Serviços.

### Processos

- Exibir uma lista de processos em execução, com nome, PID, usuário, estado e consumo de recursos, incluindo CPU e memória.
- Facilitar a leitura e a ordenação da lista, mantendo a interface limpa.
- Disponibilizar a ação **Finalizar tarefa** diretamente em cada item de processo.
- Antes de finalizar, pedir confirmação identificando o nome e o PID do processo. Cancelar deve preservar o processo; confirmar deve executar a ação e atualizar o resultado na lista.

### Desempenho

Exibir informações detalhadas e gráficos de uso ao longo do tempo para:

- **CPU:** modelo, utilização total e por núcleo, frequência, núcleos e processadores lógicos.
- **Memória RAM:** capacidade total, memória em uso e disponível, cache e swap.
- **Discos:** identificação de cada dispositivo, capacidade, atividade e taxas de leitura e gravação.
- **GPUs:** identificação de todas as GPUs, utilização e memória gráfica; detalhes adicionais quando fornecidos pelo hardware e pelo driver.
- **Adaptadores de rede:** identificação de cada adaptador, estado da conexão, velocidade do link, endereços e taxas de envio e recebimento.

Distinguir os dispositivos individualmente. Informações que o hardware ou o driver não disponibilizar devem aparecer como indisponíveis, sem valores inventados.

### Inicialização

- Listar todos os programas configurados para iniciar com o computador ou com a sessão do usuário.
- Incluir as origens de inicialização do sistema e do usuário, como entradas de autostart e unidades de inicialização aplicáveis.
- Exibir nome, comando ou executável, origem da configuração e estado habilitado ou desabilitado, quando aplicável.

### Serviços

- Listar todos os serviços do sistema e da sessão do usuário, incluindo ativos, parados e com falha.
- Mostrar nome, descrição, estado atual e configuração de inicialização, quando aplicável.
- Oferecer ações diretamente na lista, incluindo **Iniciar**, **Parar** e **Reiniciar**, conforme as operações permitidas para cada serviço.
- Solicitar autenticação administrativa quando necessária e mostrar o resultado ou o motivo de uma falha de operação.

## Critérios de aceite

- As quatro abas estão acessíveis no Gerenciador de Tarefas com visual consistente e mais limpo.
- Cada processo oferece finalização direta com confirmação; cancelar não encerra o processo.
- Desempenho apresenta detalhes de CPU, RAM, discos, GPUs e adaptadores de rede, separando os dispositivos.
- Inicialização apresenta os programas de início automático do computador e da sessão, com suas origens.
- Serviços apresenta a relação completa e permite iniciar, parar e reiniciar conforme permissões e capacidades.

Este documento registra o escopo solicitado para a 1.3; não representa funcionalidade já entregue na 1.2 Alpha 5.
