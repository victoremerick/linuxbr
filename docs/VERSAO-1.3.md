# Linux BR 1.3 — Planejamento

Status: requisitos registrados para implementação na versão 1.3.
Registro: 11/12/2026.

## Identidade visual de todo o sistema

Diretriz aprovada em 11/12/2026: usar os dois designs de avaliação do Gerenciador de Tarefas como base visual para todo o Linux BR 1.3, revisando cada programa e cada tela do sistema.

### Referências aprovadas

- **Tema escuro:** primeiro protótipo do Gerenciador de Tarefas apresentado e aprovado como referência escura (`gerenciador-tarefas-1-3.html`).
- **Tema claro:** segundo protótipo, apresentado em seguida com o tema claro fixado (`gerenciador-tarefas-1-3-claro.html`).
- As referências foram apresentadas na conversa de avaliação do design da versão 1.3 em 11/12/2026. Os protótipos exploram navegação lateral e abas compactas; a adoção do padrão visual não implica escolher uma dessas duas formas de navegação sem avaliar o contexto da tela.

### Padrão comum

- Manter a mesma linguagem visual nos dois temas: estrutura, hierarquia, tipografia, espaçamento, ícones, tabelas, botões, campos, menus, abas, gráficos e diálogos.
- Usar superfícies limpas, separadores discretos, textos legíveis e destaque consistente para seleção, foco, estados e ações.
- Definir cores semânticas compartilhadas para fundo, superfície, texto, borda, destaque, sucesso, atenção e erro, com valores próprios para cada tema.
- Manter as mesmas funções, posições de ações e comportamento ao alternar os temas.

### Escolha do usuário

- Disponibilizar **Claro** e **Escuro** em uma preferência central de aparência.
- Aplicar a escolha a todo o sistema e aos programas, preservando a preferência individual entre sessões e reinicializações.
- Alterar o tema da sessão em uso sem exigir reinicialização quando suportado e abrir novas janelas já no tema escolhido, evitando flashes do tema oposto.
- Não substituir automaticamente a preferência explícita do usuário.

### Revisão de cada programa e tela

- Inventariar todos os programas e telas do sistema e acompanhar, individualmente, o estado da revisão e da adequação visual.
- Revisar Gerenciador de Tarefas, Explorador de Arquivos, Configurações, Loja, Atualizações, recuperação, rede, discos, usuários, máquinas virtuais, Terminal e demais programas distribuídos com o sistema.
- Incluir área de trabalho, barra de tarefas, menu Iniciar, menus de contexto, notificações, propriedades, confirmações, autenticação e demais diálogos; revisar também instalação, login e recuperação conforme o contexto de uso.
- Aplicar os componentes comuns às interfaces próprias e integrar os temas de aplicações Qt, GTK e outras tecnologias distribuídas. Qualquer incompatibilidade deve ser registrada como pendência explícita da revisão.
- Conferir legibilidade, contraste, foco, estados desabilitados, ações destrutivas e gráficos em ambos os temas, sem depender apenas de cor para transmitir informação.
- Registrar a validação de cada programa ou tela com evidências nos temas claro e escuro. A revisão não se encerra apenas com a mudança do Gerenciador de Tarefas.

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

- Os dois protótipos aprovados orientam a identidade visual de todo o sistema.
- Todos os programas e telas do inventário foram revisados nos temas claro e escuro; incompatibilidades permanecem visíveis como pendências.
- A preferência de tema é central, individual por usuário, persistente e aplicada de forma consistente às telas e aos programas.
- As quatro abas estão acessíveis no Gerenciador de Tarefas com visual consistente e mais limpo.
- Cada processo oferece finalização direta com confirmação; cancelar não encerra o processo.
- Desempenho apresenta detalhes de CPU, RAM, discos, GPUs e adaptadores de rede, separando os dispositivos.
- Inicialização apresenta os programas de início automático do computador e da sessão, com suas origens.
- Serviços apresenta a relação completa e permite iniciar, parar e reiniciar conforme permissões e capacidades.

Este documento registra o escopo solicitado para a 1.3; não representa funcionalidade já entregue na 1.2 Alpha 5.
