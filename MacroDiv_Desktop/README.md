# MACRODIV

Aplicativo desktop local em Python para preparar e executar publicações no Facebook com `pywebview` + Playwright Python. A interface usa os arquivos HTML/CSS/JS deste diretório e a API nativa do pywebview. **Não há extensão MV3, bridge HTTP ou servidor HTTP local.**

## Como usar no Windows

1. Instale Python 3.10 ou superior e Google Chrome/Chromium.
2. Execute `build_windows.bat`. O script cria `.venv`, instala as dependências e gera `dist/MACRODIV.exe` com PyInstaller.
3. Abra o executável. Para usar um Chrome já autenticado, inicie-o com o mesmo perfil e a porta CDP:

   ```bat
   chrome.exe --remote-debugging-port=9222 --user-data-dir="C:\caminho\do\perfil"
   ```

   No painel, escolha **Conectar Chrome existente (CDP)** e use `http://127.0.0.1:9222`. Esta URL é apenas o endpoint CDP do Chrome; o Desktop não abre uma ponte HTTP própria.
4. Como alternativa, escolha **Iniciar Chromium com perfil**, informe a pasta do perfil e, se necessário, o executável do Chrome. O modo launch usa o Chromium do Playwright; instale-o com `playwright install chromium` se o executável não estiver disponível.
5. Importe os cookies do Facebook na aba **Cookies**, selecione grupos na aba **Meus grupos** e revise o rascunho antes de adicionar ou iniciar a fila.

Os dados do Desktop ficam em `%LOCALAPPDATA%\MacroDiv` no Windows para preservar a fila e os logs existentes. A interface carrega `ui/index.html` por uma URL `file://`; isso evita o servidor embutido do pywebview.

## Segurança da publicação

- Um worker dedicado executa as operações do Playwright; a fila executa um envio por vez.
- Antes do clique final, o código revalida texto, autor/identidade quando exigido, destino, mídia, modal único, geometria e estabilidade do controle.
- A mídia esperada precisa ter prévia visual confirmada. Sem mídia, nenhuma prévia é exigida.
- Um clique incerto ou uma observação incompleta vira `incerto`; não há novo clique, fallback de publicação ou reenvio automático. Itens em execução ao reiniciar também viram `incerto`.
- A fila salva `submission_id`, baseline, evidência, estado do modal e resultado. Resultados incertos não podem ser descartados por uma nova execução substituindo a fila.

## Fluxos de venda e Marketplace

- A aba **Marketplace** separa **Marketplace (Item)** de **Grupo de vendas (Item)**. O primeiro usa somente `https://www.facebook.com/marketplace/create/item/`; o segundo usa somente os links selecionados em **Meus grupos**.
- `macrodiv/marketplace_flows.py` implementa `publicar_marketplace_item_lote` (lotes de 1 a 6, com rotação/repetição de slots) e `publicar_grupo_venda_item` (validação de classificados e `group_sale_unsupported`). Os nomes `1.PNG`…`6.PNG` e `g1.jpg`…`g6.jpg` são ordenados na sequência solicitada; nomes personalizados mantêm a ordem escolhida.
- Os fluxos usam o `BrowserService`/Playwright e o `LogManager` existente, gravando automaticamente em `envios.jsonl` e `envios.txt`. Um clique final incerto não é repetido.
- A aba permite remover uma foto individualmente ou todos os anexos de um rascunho sem apagar a biblioteca local.
- O QR Code do pop-up de apoio apunta para `https://link.mercadopago.com.br/sistemsmart`.

## Testes

```bat
py -3 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements-build.txt
python -m unittest discover -s tests -v
node tests/runtime_smoke.js
node tests/runtime_rules.js
```

Os testes Python não precisam abrir o Facebook. Não há E2E real contra Facebook/Chrome/CDP nesta etapa; valide primeiro em um grupo de teste e revise o resultado antes de qualquer nova tentativa manual.

## Estrutura

- `main.py`: entrada pywebview e URL `file://`.
- `macrodiv/browser.py`: worker dedicado e conexão CDP/launch.
- `macrodiv/automation.py`: barreiras de publicação e observação.
- `macrodiv/marketplace_flows.py`: lotes do Marketplace e itens em grupos de vendas.
- `macrodiv/queue.py`: fila serial persistente e recuperação conservadora.
- `macrodiv/desktop.py`: API local exposta ao JavaScript.
- `macrodiv/page/`: scripts de DOM, leitura e confirmação, injetados no Chromium controlado.
- `ui/`: interface local e assets.
- `MacroDiv_Desktop.spec`: empacotamento PyInstaller one-file.

## Limitação de build deste ambiente

O sandbox atual é Linux e não possui Wine/Windows. O script e o spec são para build nativo no Windows; um binário Linux não deve ser renomeado para `.exe`. O build PyInstaller também exigiu a biblioteca de desenvolvimento do Python no ambiente de build.
