# Extrator de fichas

O app recebe até 200 fichas por lote. O resultado aparece em três colunas em ordem decrescente de código. **Copiar tudo** copia o conteúdo separado por tabulações para colar no Excel, preservando o texto original do campo 2.

## Rodar no Windows

Em Python 3.12 ou 3.13, execute `python -m pip install -r requirements.txt` e abra `Abrir extrator web.cmd`. A página fica disponível em `http://127.0.0.1:8767/`. O Windows OCR em português complementa o RapidOCR. No Linux, a segunda leitura usa Tesseract com o idioma `por`.

## Servidor

O [guia de publicação](docs/DEPLOY.md) documenta o contêiner, o proxy HTTPS e as verificações. O extrator processa os JPGs em memória e não grava as fichas no repositório.
