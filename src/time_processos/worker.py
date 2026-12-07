"""Um processo de SO por execução: deadline encerra inclusive chamadas travadas."""
import json
import sys
from pathlib import Path


def main():
    from . import main as pipeline
    from .lote import Documento
    from .tools import sandbox_tools
    pedido = Path(sys.argv[1]).resolve()
    dados = json.loads(pedido.read_text(encoding="utf-8"))
    d = dados["doc"]
    d["arquivo"] = Path(d["arquivo"])
    d["fontes"] = [Path(p) for p in d["fontes"]]
    d["anexos"] = [Path(p) for p in d["anexos"]]
    # Existing tools resolve their sandbox root at invocation time.
    sandbox_tools.SANDBOX_DIR = pedido.parent / "sandbox"
    sandbox_tools.ENTRADA_DIR = sandbox_tools.SANDBOX_DIR / "entrada"
    import os
    os.environ["TIME_PROCESSOS_LUCI"] = "1" if dados["luci"] else "0"
    r = pipeline._gerar(Documento(**d), dados["luci"], dados["job"], dados["material"])
    (pedido.parent / "resultado_worker.json").write_text(json.dumps({
        "ok": r.ok, "parecer": r.parecer, "erro": r.erro,
    }, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
