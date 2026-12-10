# Publicador de metadados APT

Este servico pertence ao computador de publicacao, separado do servidor web. Nao deve ser habilitado nos clientes da distribuicao. Os caminhos e o usuario dos arquivos de servico representam a implantacao do laboratorio e precisam ser ajustados em outro publicador.

O diretorio privado contem refresh.py, publish.sh e publisher.json. O JSON aponta para uma copia local confiavel do repositorio, para o diretorio GnuPG privado e para o fingerprint autorizado. A chave SSH de publicacao fica no publicador. Nenhuma chave privada e enviada ao servidor web.

O temporizador verifica a renovacao a cada 12 horas e depois da inicializacao. O servidor PHP publica somente os metadados previamente assinados. A copia local confiavel deve ser substituida pelo novo repositorio a cada publicacao de versao. O publicador precisa estar disponivel antes de vencer a validade de 14 dias; os clientes bloqueiam metadados vencidos.
