# diff-pr-validator

**[☕ Apoie no Ko-fi](https://ko-fi.com/otimitare)**

Diff / PR validator — validate agent-generated diffs and pull requests locally: apply the diff on a temp copy, run lint and tests, get a report. Validador local de diff/PR gerado por agente de código: aplica, roda lint e testes, e diz o que quebrou.

![Python](https://img.shields.io/badge/python-3.8%2B-blue)
![stdlib only](https://img.shields.io/badge/deps-stdlib%20only-green)

Validador local de diff/PR gerado por agente de código. Ele recebe um diff
(`.patch`/`.diff`) ou um diretório de repositório, aplica o diff numa cópia
temporária (sem tocar no original), roda lint básico e os testes do projeto,
e gera um relatório dizendo o que passou e o que quebrou.

> Ferramenta 100% local. Não há integração com GitHub API nem revisão por IA.

## Requisitos

- Python 3.8+ (só biblioteca padrão)
- `git` (para aplicar o diff; se não houver, usa o comando `patch`)

## Como rodar

Validar um repositório como ele está:

```bash
python3 validator.py --repo ./meu-repo
```

Aplicar um diff e validar o resultado:

```bash
python3 validator.py --diff exemplo.patch --repo ./meu-repo
```

Salvar o relatório em JSON e também mostrar na tela:

```bash
python3 validator.py --diff exemplo.patch --repo ./meu-repo --output relatorio.json
python3 validator.py --diff exemplo.patch --repo ./meu-repo --format json
```

Opções:

| Opção | Descrição |
| --- | --- |
| `--repo DIR` | Diretório do repositório a validar (obrigatório). |
| `--diff ARQUIVO` | Arquivo `.patch`/`.diff` a aplicar antes de validar (opcional). |
| `--output ARQUIVO` | Salva o relatório: `.json` grava JSON, outra extensão grava texto. |
| `--format text\|json` | Formato do relatório no stdout (padrão: `text`). |
| `--timeout SEGUNDOS` | Tempo máximo por comando executado (padrão: 120). |

Código de saída: `0` = tudo passou; `1` = alguma verificação falhou;
`2` = erro de uso/ambiente (repo ou diff inexistente, falha interna).

## O que ele verifica

1. **`diff_apply`** — o diff aplica limpamente? Usa `git apply` e, se falhar,
   tenta `patch -p1`. Se não aplicar, lint e testes são pulados.
2. **`lint`** — `python -m py_compile` nos arquivos Python alterados pelo
   diff (ou em todos os `.py` do repo, quando não há diff). Se `ruff` ou
   `flake8` estiverem instalados, eles rodam como complemento.
3. **`tests`** — roda a suíte de testes do repo: `pytest` se disponível,
   senão `unittest discover` (biblioteca padrão).

## Formato do relatório

### Texto (padrão)

```text
Relatório diff-pr-validator
Repositório: /caminho/do/repo
Diff: /caminho/do/exemplo.patch
Resultado geral: FALHOU
Duração: 0.2s

Arquivos alterados:
  - calc.py (+1 -1)

Verificações:
  [OK  ] diff_apply: diff aplicado com git apply
  [OK  ] lint: py_compile OK em 1 arquivo(s) Python
  [FALHOU] tests: unittest encontrou falhas: FAIL test_add (test_calc.TestCalc.test_add)
         ...
```

### JSON (`--output relatorio.json` ou `--format json`)

```json
{
  "tool": "diff-pr-validator",
  "version": "0.1.0",
  "repo": "/caminho/do/repo",
  "diff": "/caminho/do/exemplo.patch",
  "overall": "failed",
  "duration_seconds": 0.2,
  "changed_files": [
    { "path": "calc.py", "added": 1, "removed": 1 }
  ],
  "checks": [
    { "name": "diff_apply", "status": "passed",
      "detail": "diff aplicado com git apply", "output": "" },
    { "name": "lint", "status": "passed",
      "detail": "py_compile OK em 1 arquivo(s) Python", "output": "" },
    { "name": "tests", "status": "failed",
      "detail": "unittest encontrou falhas: FAIL test_add (...)",
      "output": "..." }
  ]
}
```

Status possíveis de cada verificação: `passed`, `failed`, `skipped`
(sem arquivos Python / sem testes / diff não aplicado) e `error`.

## Testes do próprio validador

O projeto inclui um repositório de teste em `fixtures/repo-teste`
(`calc.py` + `test_calc.py`, 2 testes) e três diffs em `fixtures/diffs`:

- `good.patch` — adiciona `multiply()` e seu teste; tudo passa.
- `broken-test.patch` — troca `a + b` por `a - b`; o teste `test_add` falha.
- `broken-syntax.patch` — deixa `return a +` incompleto; o lint acusa
  `SyntaxError` e os testes falham ao importar o módulo.

Para rodar a suíte automatizada (8 testes, em `tests/test_validator.py`):

```bash
python3 -m unittest discover -s tests -v
```

Exemplos manuais:

```bash
python3 validator.py --repo fixtures/repo-teste
python3 validator.py --diff fixtures/diffs/good.patch --repo fixtures/repo-teste
python3 validator.py --diff fixtures/diffs/broken-test.patch --repo fixtures/repo-teste
python3 validator.py --diff fixtures/diffs/broken-syntax.patch --repo fixtures/repo-teste
```

## Estrutura

```text
diff-pr-validator/
├── validator.py                  # CLI do validador (só biblioteca padrão)
├── README.md                     # este arquivo
├── tests/
│   └── test_validator.py         # testes automatizados do validador
└── fixtures/
    ├── repo-teste/               # repo de exemplo (calc.py + test_calc.py)
    │   ├── calc.py
    │   └── test_calc.py
    └── diffs/
        ├── good.patch            # diff bom
        ├── broken-test.patch     # diff que quebra um teste
        └── broken-syntax.patch   # diff com erro de sintaxe
```

## Limitações

- Só valida projetos Python (lint via `py_compile`; testes via
  `pytest`/`unittest`). Outras linguagens não têm lint nem testes rodados —
  o diff ainda é aplicado e inspecionado, e os testes ficam como `skipped`.
- Não valida se o diff faz sentido (revisão de código) nem se comunica com
  GitHub: não abre PR, não comenta, não lê issues.
- A aplicação do diff usa `git apply`/`patch -p1`; diffs gerados com outros
  formatos ou com caminhos fora do padrão podem não aplicar.
- O repositório é copiado sem o diretório `.git`; validações que dependem
  do histórico git não funcionam na cópia.
```

## Licença

Uso local, sem licença definida.
