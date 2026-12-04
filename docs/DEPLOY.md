# Publicação do extrator

A instância da Oracle usa Nginx para HTTPS. O Docker publica o app apenas em `127.0.0.1:8768`. A porta interna do contêiner é `8767`.

1. Copie `.env.example` para `.env` e configure `EXTRATOR_PUBLIC_ORIGIN` com a URL pública, sem barra final.
2. Execute `docker compose up -d --build --wait` na pasta de instalação.
3. Configure no Nginx um site HTTPS cujo upstream é `http://127.0.0.1:8768`. Use `client_max_body_size 30m` e `proxy_read_timeout 120s`. Preserve a rota do desafio ACME para renovação.
4. Verifique `/health` e faça um teste de OCR pela URL HTTPS.

Para atualizar uma instalação existente, avance a cópia do Git com `git pull --ff-only`, rode novamente o Compose e confirme a saúde pública. Em seguida, teste o botão **Copiar tudo** com um lote pequeno.
