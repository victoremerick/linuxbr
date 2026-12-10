# 100 novas propostas para o Linux BR

Os itens 101 a 200 complementam as [primeiras 100 propostas](PROPOSTAS-PROXIMA-VERSAO.md). O planejamento também inclui a [meta de adicionar 10.000 aplicativos à Loja](#expansão-da-loja-em-10000-aplicativos). Ao implementar cada item, registre o caminho na interface, as condições de funcionamento e uma evidência de aceite.

[Implementação e evidências por área](../reports/propostas-101-200/README.md)

## Instalação, primeiro uso e migração

101. **Verificar a ISO pela interface.** Conferir o SHA-256 e a assinatura com uma chave conhecida e mostrar a versão, a edição e o resultado antes de preparar a mídia.
102. **Conferir o disco selecionado antes da gravação.** Guardar um identificador estável do disco de destino e pedir nova confirmação se a unidade desaparecer, for trocada ou mudar de capacidade.
103. **Separar sistema e dados pelo assistente.** Oferecer layouts guiados para manter o sistema e a pasta pessoal em partições ou discos diferentes, com prévia da capacidade de cada destino.
104. **Configurar dual boot UEFI.** Mostrar as entradas já cadastradas no firmware, verificar a presença do Windows e permitir escolher o sistema padrão, com opção de restaurar a ordem anterior.
105. **Criptografar o disco na instalação.** Oferecer LUKS com criação e conferência da chave de recuperação antes de concluir o particionamento.
106. **Definir o nome do computador no primeiro uso.** Sugerir um nome editável, aplicar a configuração do sistema e conferir se o nome resolve localmente.
107. **Conectar a redes 802.1X na configuração inicial.** Permitir escolher o método suportado, conferir a autoridade de certificação e validar a conexão antes do login corporativo.
108. **Identificar arquivos do OneDrive sob demanda na migração.** Distinguir arquivos presentes de referências remotas e mostrar o que precisa ser baixado antes de copiar.
109. **Migrar associações de arquivos do Windows.** Mapear os tipos de documento para aplicativos disponíveis no Linux BR e deixar a pessoa revisar cada alteração de programa padrão.
110. **Importar contatos e calendários.** Ler arquivos VCF e ICS locais, apresentar duplicatas e deixar a pessoa escolher o que importar para o destino compatível.

## Explorador e documentos

111. **Localizar arquivos duplicados por conteúdo.** Agrupar cópias idênticas, mostrar os caminhos e permitir escolher manualmente quais conservar.
112. **Criar um manifesto de integridade.** Gerar somas de verificação para uma seleção de arquivos e conferir, em outra pasta ou máquina, quais estão íntegros, alterados ou ausentes.
113. **Definir a retenção da Lixeira por volume.** Configurar limites de idade e espaço e revisar os itens que seriam eliminados antes da limpeza.
114. **Revisar o conteúdo antes de descompactar.** Mostrar tamanho expandido, conflitos e caminhos inválidos antes de extrair para a pasta escolhida.
115. **Dividir e reunir arquivos grandes.** Definir o tamanho máximo de cada parte e validar a integridade do arquivo reconstruído.
116. **Importar fotos de câmeras e cartões.** Organizar as cópias por data de captura e identificar arquivos já importados, com revisão antes de qualquer ação no cartão.
117. **Remover metadados ao exportar cópias.** Mostrar dados como localização, autor e histórico de edição disponíveis em imagens e PDFs e permitir escolher quais remover da cópia.
118. **Abrir um mapa de espaço a partir de uma pasta.** Dimensionar subpastas por uso de armazenamento e oferecer uma opção para desconsiderar outras unidades montadas.
119. **Criar PDF pesquisável a partir de digitalizações.** Reconhecer texto localmente em português, preservar a imagem das páginas e permitir pesquisa no PDF salvo.
120. **Reparar atalhos quebrados em lote.** Procurar os destinos em uma nova pasta e revisar as correspondências antes de atualizar os atalhos.

## Área de trabalho e produtividade

121. **Configurar a barra de tarefas por monitor.** Escolher em quais telas ela aparece e se cada barra lista todas as janelas ou apenas as da respectiva tela.
122. **Criar listas rápidas para aplicativos fixados.** Fixar pastas e documentos escolhidos no menu de contexto do aplicativo e remover entradas sem apagar os arquivos.
123. **Organizar os aplicativos fixados em pastas do Iniciar.** Agrupar atalhos, editar o nome da pasta e reordenar os itens com mouse ou teclado.
124. **Identificar conflitos de atalhos globais.** Informar quais ações disputam a mesma combinação, permitir redefinir uma delas e restaurar cada atalho ao padrão.
125. **Adicionar relógios de outros fusos.** Fixar cidades no calendário da barra de tarefas e mostrar o dia correspondente quando a diferença cruzar a meia-noite.
126. **Gravar uma janela ou monitor.** Escolher a área, incluir áudio opcional, pausar e revisar a gravação local antes de exportar.
127. **Criar regras por janela.** Aplicar visibilidade acima de outras janelas, tamanho mínimo e comportamento de foco a aplicativos específicos, com prévia e reversão.
128. **Consultar uma agenda local na barra de tarefas.** Mostrar compromissos dos calendários já configurados, pesquisar por data ou assunto e programar lembretes locais.
129. **Fixar rascunhos na área de trabalho.** Criar notas que salvam automaticamente e podem ser pesquisadas pelo conteúdo ou retiradas da tela sem serem apagadas.
130. **Ativar um modo de apresentação.** Escolher o monitor compartilhado, manter a tela ativa e suspender avisos nessa saída pelo período da apresentação, com restauração das preferências ao sair.

## Acessibilidade e dispositivos

131. **Gerar legendas locais para o áudio escolhido.** Selecionar a fonte de áudio e ajustar tamanho, posição e atraso das legendas na tela.
132. **Ditar texto offline por atalho.** Iniciar e interromper o ditado em um campo compatível, com indicação do microfone ativo e bloqueio em campos de senha.
133. **Navegar com um único acionador.** Percorrer controles por varredura, ajustar a velocidade e testar o acionador antes de habilitar o recurso.
134. **Clicar por permanência do ponteiro.** Configurar o tempo de espera e exibir uma indicação de cancelamento ao mover o ponteiro.
135. **Usar uma régua de leitura na tela.** Realçar a linha ou a faixa sob o ponteiro com altura, opacidade e posições ajustáveis pelo teclado.
136. **Conferir o contraste de um tema antes de aplicar.** Medir a legibilidade de texto, foco e itens selecionados em uma prévia dos controles do sistema.
137. **Configurar sinais visuais e táteis para alertas.** Associar padrões a chamadas e alarmes e testar o sinal em dispositivos compatíveis.
138. **Configurar e testar uma linha Braille.** Detectar o dispositivo, escolher idioma e tabela e verificar a leitura e os comandos com uma frase de teste.
139. **Exportar o mapa de atalhos pessoais.** Gerar uma lista pesquisável e uma versão para impressão com os atalhos efetivos de cada área do sistema.
140. **Configurar um nobreak pelo painel.** Testar a leitura de eventos e programar avisos e desligamento controlado conforme a bateria reportada pelo dispositivo.

## Loja Linux BR

141. **Paginar resultados e combinar filtros.** Mostrar o total da consulta, permitir cruzar plataforma, formato e categoria e manter a posição ao voltar de uma ficha.
142. **Criar uma lista de desejos privada.** Guardar aplicativos de interesse e avisar, se a pessoa optar, quando aparecer o formato preferido.
143. **Salvar pesquisas da Loja.** Registrar termos e filtros e destacar os novos resultados de uma consulta quando o catálogo for atualizado.
144. **Enviar correções de fichas para revisão.** Permitir sugerir correções de nome, licença ou link com evidência, providenciando estado e histórico no painel de gestão.
145. **Revisar um lote editorial antes de publicar.** Mostrar fichas novas, alteradas e removidas em relação à revisão ativa e permitir reativar a última revisão válida.
146. **Preparar um conjunto de aplicativos para instalação offline.** Exportar pacotes e dependências redistribuíveis de fontes compatíveis para mídia externa e conferir sua integridade no destino.
147. **Registrar AppImages na Biblioteca.** Guardar caminho, versão, origem informada e hash do arquivo, com ações para abrir, trocar a cópia selecionada e remover o atalho.
148. **Trocar o formato de um aplicativo com prévia.** Migrar os ajustes suportados entre DEB, Flatpak ou Snap e permitir abrir o novo formato antes de remover o anterior.
149. **Buscar na Loja aplicativos para abrir um tipo de arquivo.** Usar o tipo identificado pelo Explorador para sugerir opções, sem enviar o arquivo ou seu conteúdo.
150. **Mostrar mudanças de licença e de cobrança.** Indicar o que mudou nas condições verificadas de um aplicativo e a data da informação, com link para a fonte responsável.

## Programas Windows, jogos e webapps

151. **Inspecionar um instalador Windows antes de executar.** Ler a arquitetura, a versão e os metadados de assinatura disponíveis de EXE ou MSI e mostrar o hash para conferência.
152. **Escolher a GPU por jogo.** Selecionar a integrada ou dedicada no atalho quando o sistema oferecer essa opção e indicar qual GPU foi usada na execução.
153. **Registrar tempos de quadro de uma sessão de jogo.** Mostrar a distribuição dos tempos, quedas de desempenho e uso de recursos para a sessão que a pessoa decidir medir.
154. **Fazer backup dos salvamentos de jogo separadamente.** Identificar pastas de progresso conhecidas, restaurar um jogo sem modificar o prefixo inteiro e revisar conflitos.
155. **Mover a biblioteca de jogos para outro disco.** Conferir o espaço, copiar e verificar o conteúdo antes de alterar a localização usada pelos lançadores.
156. **Consultar requisitos de DRM e antitrapaça na ficha do jogo.** Mostrar as condições publicadas pelo fornecedor e identificar quando o funcionamento no Linux BR ainda carece de evidência.
157. **Abrir links em um webapp instalado.** Permitir escolher quais endereços o webapp pode receber do sistema e apresentar o seletor quando houver mais de um perfil.
158. **Abrir um webapp como convidado.** Usar uma sessão temporária sem as contas pessoais e apagar seu armazenamento quando a última janela de convidado fechar.
159. **Expor ações rápidas do manifesto de um webapp.** Disponibilizar no menu do aplicativo ações como **Novo documento** quando o destino pertencer à origem autorizada.
160. **Gerenciar downloads por perfil de webapp.** Mostrar origem, progresso, destino e histórico de cada perfil, com ação para limpar o histórico sem apagar os arquivos.

## Redes e periféricos

161. **Configurar DNS criptografado por perfil de rede.** Escolher servidores compatíveis, verificar se a conexão criptografada funciona e mostrar quando a resolução usa o modo alternativo autorizado.
162. **Conferir rotas e DNS de uma VPN dividida.** Mostrar quais redes e domínios passam pelo túnel e testar as rotas escolhidas antes de salvar a configuração.
163. **Diagnosticar IPv6 separadamente.** Identificar recebimento de anúncios do roteador, resolução DNS, rota e alcance IPv6, mantendo o resultado IPv4 visível para comparação.
164. **Definir uma conexão de reserva por local.** Priorizar Ethernet ou Wi-Fi e testar a troca para a conexão de reserva em caso de queda, respeitando a preferência de rede tarifada.
165. **Criar perfis de VLAN para interfaces físicas.** Validar o identificador, a interface de origem e o tamanho de quadro e testar a conectividade antes de aplicar alterações.
166. **Disponibilizar pastas SMB selecionadas para consulta offline.** Guardar uma cópia local para leitura, mostrar a data da última atualização e permitir atualizá-la ao reconectar.
167. **Aplicar perfis de cor ICC por monitor.** Associar um perfil ao equipamento, mostrar uma prévia e voltar à configuração anterior se a pessoa perder a imagem ou recusar o resultado.
168. **Liberar impressão por PIN.** Oferecer o envio de trabalhos retidos a impressoras que anunciem o recurso e orientar a liberação no equipamento.
169. **Diagnosticar perfis de áudio Bluetooth.** Mostrar a diferença entre os modos de mídia e chamadas e permitir alternar ou testar um deles, com informação do codec quando disponível.
170. **Digitalizar frente e verso em um PDF.** Visualizar, girar, remover e reordenar páginas antes de reunir os lados em um documento.

## Atualizações, backups e recuperação

171. **Promover um lote APT com versões fixadas.** Registrar versões e hashes de um lote em um manifesto assinado e promover o mesmo conjunto entre teste e produção.
172. **Aplicar atualizações do sistema por mídia removível.** Preparar um lote assinado, conferir arquitetura, edição e dependências e apresentar o resultado da aplicação offline.
173. **Condicionar atualizações a energia, rede e espaço.** Definir limites para bateria, conexão tarifada e espaço disponível e mostrar por que a atualização foi adiada.
174. **Acompanhar a saúde dos espelhos APT.** Conferir a disponibilidade, a validade dos índices, a assinatura e o atraso em relação à revisão publicada.
175. **Mostrar correções de segurança aplicáveis.** Relacionar avisos da fonte oficial às versões instaladas e informar qual versão contém a correção disponível.
176. **Renovar a chave de assinatura do repositório em etapas.** Mostrar a transição entre chaves, conferir a distribuição da chave nova por grupo e avisar antes do vencimento da anterior.
177. **Restaurar um sistema inteiro em um disco novo.** Usar uma imagem de backup, conferir a identidade e a capacidade do destino e revisar as partições a criar.
178. **Iniciar uma cópia restaurada em VM isolada.** Conferir se ela chega ao login e se os serviços esperados respondem, preservando a instalação em uso.
179. **Medir perda aceitável de dados e tempo de recuperação.** Comparar a idade do último backup válido e a duração do último ensaio com os limites definidos para cada equipamento.
180. **Copiar um disco degradado para uma imagem recuperável.** Priorizar a leitura da origem sem escrita, registrar blocos ilegíveis e retomar a tentativa sobre a mesma imagem.

## Segurança e administração de organizações

181. **Criar grupos dinâmicos de computadores.** Combinar edição, versão, unidade e etiquetas administradas e mostrar quando cada equipamento entra ou sai de um grupo.
182. **Cadastrar equipamentos em lote.** Emitir códigos de uso único com expiração, já associados à unidade de destino, e mostrar o estado de uso ou revogação.
183. **Configurar uma sessão de quiosque.** Escolher o aplicativo permitido, definir se os dados da sessão são descartados e oferecer uma saída autenticada para manutenção.
184. **Autorizar uma ação administrativa temporária.** Conceder somente a operação aprovada, vinculada à identidade, ao motivo e ao prazo registrados.
185. **Vincular falhas críticas a chamados internos.** Agrupar avisos da mesma ocorrência e registrar o dispositivo, o horário e o identificador do chamado escolhido pela equipe.
186. **Renovar o certificado de identidade do equipamento.** Trocar o certificado antes de expirar e conferir o novo vínculo com o serviço de gestão.
187. **Entrar com chave física e PIN.** Oferecer a autenticação em dispositivos compatíveis e testar uma forma de recuperação local antes de habilitar a política.
188. **Controlar classes de periféricos USB.** Revisar regras por tipo de dispositivo e permitir exceções por inventário, preservando opções de teclado e acessibilidade.
189. **Isolar administrativamente um equipamento.** Permitir a quarentena reversível de um dispositivo gerenciado, com registro do motivo e manutenção do canal autenticado de gestão.
190. **Exportar a lista de componentes do sistema.** Gerar um inventário de componentes de software em formato SBOM com versão, arquitetura e origem de pacotes e bibliotecas instalados.

## Linux BR VM Server

191. **Configurar alta disponibilidade com quórum.** Reiniciar uma VM em outro host elegível após confirmar que a instância anterior parou, com registro da decisão.
192. **Ordenar a partida de VMs por dependências.** Aguardar sinais de prontidão das máquinas necessárias e informar por que um serviço dependente ficou em espera.
193. **Programar backups consistentes de convidados.** Usar o agente do convidado onde houver suporte e registrar quando a cópia teve consistência de aplicação ou apenas de disco.
194. **Usar discos descartáveis em laboratórios.** Criar uma camada temporária sobre um modelo e descartá-la ao encerrar o exercício, mediante opção escolhida na criação.
195. **Aplicar firewall por interface virtual.** Revisar as regras antes de ativar e testar o isolamento entre convidados que compartilham a mesma rede.
196. **Preparar a atribuição de PCI ou GPU a uma VM.** Mostrar grupos IOMMU, dispositivos que o host ainda usa e a possibilidade de devolver o dispositivo ao hospedeiro.
197. **Exportar VMs no formato OVF.** Gerar um pacote portátil quando o hardware virtual for compatível e informar quais propriedades exigirão ajuste na importação.
198. **Personalizar convidados com cloud-init.** Definir nome, rede e chave pública por VM, validar o perfil e registrar quais parâmetros chegaram ao convidado.
199. **Retirar um host da escala para manutenção.** Listar as VMs afetadas, sugerir destinos elegíveis e verificar que o host está livre antes de liberar a manutenção.
200. **Definir limites de leitura e escrita por disco virtual.** Ajustar taxa de operações e banda por disco e mostrar quando o limite incide sobre o convidado.

## Expansão da Loja em 10.000 aplicativos

**Meta adicional.** Incluir pelo menos **10.000 novos aplicativos distintos** no total, com contribuição de **Windows, Linux e webapps**. O último levantamento documentado tem **27.089 entradas de catálogo**, sendo 15.992 Windows, 11.001 Linux e 96 webapps. A contagem da expansão será por produto, usando a comparação com uma revisão de referência do índice para medir o ganho líquido. [Inventário atual da Loja](../reports/catalogo-loja/README.md)

| Plataforma | Origem e validação para inclusão |
| --- | --- |
| Windows | Consultar manifestos de fontes que permitam o uso dos metadados e páginas oficiais de fornecedores. Confirmar nome, identificador, publicador e destino do instalador ou do manifesto. Indicar separadamente a situação do teste no Wine ou no executor escolhido. |
| Linux | Aproveitar índices de aplicativos e gerenciadores já integrados, como AppStream, Flathub, Snap e Homebrew, quando a fonte permitir. Conferir plataforma e identificar pacotes voltados ao usuário. Registrar as opções de formato na ficha do produto. |
| Webapps | Identificar serviços com uma página funcional de uso e origem HTTPS verificável. Registrar o endereço canônico, o favicon e se a forma de uso avaliada foi site, janela própria do Chromium ou aplicativo web instalável. Testar a abertura sem usar contas pessoais. |

- **Conferir a identidade de cada candidato.** Consolidar nomes alternativos e variantes de formato, fonte, versão, arquitetura e idioma na mesma ficha. Encaminhar correspondências incertas para revisão. Runtimes, bibliotecas auxiliares e entradas duplicadas ficam fora da meta.
- **Publicar em lotes auditáveis.** Gerar um inventário com nomes, identificadores, fontes, links, data da verificação e ação disponível. Mostrar por plataforma quantos produtos entraram, mudaram ou saíram e o ganho líquido em relação à revisão inicial.
- **Verificar metadados de todas as inclusões e testar por amostragem.** Exercitar busca, abertura ou instalação em amostras das três plataformas e de fontes e categorias diferentes. Na ficha, registrar o teste por versão, formato e executor, com os estados aplicáveis de descoberta e validação.
- **Aceite da meta.** O inventário normalizado deve ganhar pelo menos 10.000 produtos ativos em relação à revisão inicial após descontar as retiradas, com inclusões nas três plataformas. Os lotes devem aparecer tanto na Loja do sistema quanto no catálogo público quando aplicáveis, com busca utilizável e revisão anterior recuperável.
