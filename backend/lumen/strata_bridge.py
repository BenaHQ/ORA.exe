"""Executed with the Python shipped by Strata to read its own signed model catalog."""
import argparse
import json
import os
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

WIRE = sys.stdout


def emit(event):
    print(json.dumps(event), file=WIRE, flush=True)


def catalog_models(catalog, installed_only=False):
    from strata_control import fit_label, hy4_family, hy4_gguf, inkling_family, ling32_family, qwen4_family

    models, families, _, _ = catalog.tables()
    setup = catalog.strata.setup_module()
    shipped = catalog.src / "data"
    hardware = catalog.hardware()
    for group in catalog.strata.model_table(hardware):
        family = group["family"]
        info = families.get(family, {})
        for row in group["sizes"]:
            installed = catalog.installed_with_files(row["id"])
            if installed_only and not installed or not installed_only and row.get("offered") is False:
                continue
            variant = row["model"]
            original = catalog.strata.own_size(family, variant) or models.get(variant, {})
            path = getattr(setup, "OWN_PATH_FAMILIES", {}).get(family, {})
            placement = next((row[key] for key in ("qwen4", "hy4", "ling32", "inkling") if row.get(key)), {})
            mode = placement.get("mode") or (placement.get("fit") or {}).get("mode")
            ngram = 0
            repo = original.get("repo")
            sources = []
            if family == qwen4_family.FAMILY:
                if qwen4_family.is_gguf_build(variant):
                    repo = qwen4_family.GGUF_REPO
                    weights, ngram = (qwen4_family.gguf_files(variant)[role][1] for role in ("shard1", "shard2"))
                else:
                    sources = qwen4_family.sources(env={}, cfg={}, shipped=shipped / "qwen4-sources.json")
                    weights = qwen4_family.size_of(qwen4_family.build_file(variant))
                    ngram = qwen4_family.size_of(qwen4_family.ple_file(placement.get("ple") or "Q4"))
            else:
                weights = int((row.get("fit_gb") or row["download_gb"]) * 1e9)
                if family == hy4_family.FAMILY and original.get("gguf"):
                    repo = hy4_gguf.REPO
                    weights, ngram = (hy4_gguf.size_of(name) for name in hy4_gguf.shard_names(variant))
                elif family == hy4_family.FAMILY:
                    sources = hy4_family.sources(env={}, cfg={}, shipped=shipped / "hy4-sources.json")
                    ngram = hy4_family.FILES[hy4_family.ENGRAM_FILE][0]
                    weights = hy4_family.FILES.get(f"Hy4-Flash-{variant}.strata", (weights,))[0]
                elif family == ling32_family.FAMILY:
                    sources = ling32_family.sources(env={}, cfg={}, shipped=shipped / "ling32-sources.json")
                elif family == inkling_family.FAMILY:
                    sources = inkling_family.sources_for(inkling_family.build_file(variant),
                                                         env={}, cfg={}, shipped=shipped / "inkling-sources.json")
                elif original.get("download_gb"):
                    ngram = round(fit_label.table_gb(family, variant, original) * 1e9)
            if not repo:
                urls = [source.get("base") or source.get("url") or "" for source in sources]
                urls.extend([path.get("hf", ""), info.get("hf", "")])
                match = next((found for url in urls if (found := re.match(
                    r"https://huggingface\.co/([\w.-]+/[\w.-]+)(?:/|$)", url))), None)
                repo = match[1] if match else None
            engine_exists = placement.get("engine_exists")
            if mode == "short" or engine_exists is False:
                fit = "unsupported"
            elif mode in ("resident", "hybrid", "unified", "drive", "cross_tier_ssd"):
                fit = "drive" if mode == "cross_tier_ssd" else mode
            else:
                fit = {"fits": "fits", "may run slower": "slower"}.get(row.get("on_this_pc"), "unknown")
            room = (hardware.get("ram_gb") or 0) + fit_label.card_room_gb(hardware.get("gpus"))
            yield {"id": row["id"], "family": family, "family_title": group["title"], "variant": variant,
                   "repo": repo, "about": row["about"], "format": ".strata" if family == qwen4_family.FAMILY
                   and not qwen4_family.is_gguf_build(variant) else row.get("format"),
                   "gb": row["download_gb"], "weight_bytes": weights or 0, "ngram_bytes": ngram or 0,
                   "installed": bool(row.get("files_on_disk") or installed), "vision": row.get("images", False),
                   "fit": fit, "weights_fit": weights <= room * 1e9 if weights and room else None,
                   "context": placement.get("context"), "experimental": row.get("experimental", False)}


def run(root, action, args):
    sys.path.insert(0, root)
    if sys.platform == "win32":
        sys.modules["_wmi"] = None
    from strata_cli.launch.catalog import Catalog
    from strata_cli.launch.runner import Runner
    from strata_cli.launch.settings import LaunchSettings
    from strata_cli.update_cmd import _feed_source, default_components_dir
    from strata_control import engine_component as ec, feed as feedmod, shape_engine, signing, updater

    from strata_cli import handover, version

    if not os.environ.get(handover.ENV_OFF):
        target, _, _ = handover.find_target(version())
        if target and target.resolve() != Path(root).resolve():
            return subprocess.call([str(handover.bundled_python(target)), "-I", "-X", "utf8",
                                    __file__, str(target), action, *args], stdout=WIRE)

    if action == "qwen4-gguf-reader":
        from strata_control import qwen4_family

        model, data_dir, model_path = args
        if not qwen4_family.is_gguf_build(model):
            return {"present": False}
        if model_path:
            folder = Path(model_path).expanduser()
            if folder.is_file():
                folder = folder.parent
        else:
            catalog = Catalog(src=root)
            data = Path(data_dir).expanduser() if data_dir else catalog.data_dir_for(qwen4_family.FAMILY, model)
            folder = catalog.model_folder(data, qwen4_family.FAMILY, model)
        name, size, _ = qwen4_family.gguf_files(model)["mmproj"]
        reader = folder / name
        return {"present": reader.is_file() and reader.stat().st_size == size
                and not reader.with_name(reader.name + ".part").exists()}

    if action in ("catalog", "catalog-local", "installed"):
        catalog = Catalog(src=root)
        setup = catalog.strata.setup_module()
        if hasattr(setup, "feed_models_setup"):
            setup.feed_models_setup(fetch=action == "catalog")
        if action != "installed":
            return {"models": list(catalog_models(catalog))}
        from strata_cli.launch import custom
        from strata_control import models as validator

        installed = list(catalog_models(catalog, installed_only=True)) if catalog.installed_configs() else []
        seen = {row["id"] for row in installed}
        for row in custom.entries(catalog):
            tag = row["id"]
            if tag not in seen and catalog.installed_with_files(tag):
                installed.append({"id": tag, "family": "", "variant": tag, "family_title": row["display_name"],
                                  "weight_bytes": row.get("bytes", 0), "custom": True})
        compatible = []
        components = default_components_dir(ec)
        usable = {}
        for path in args:
            try:
                details = validator.plan_import(path)
            except (validator.ProfileError, OSError, ValueError):
                continue
            choice = details.get("candidate_selection")
            if not choice or details.get("file_set_status") != "plausible":
                continue
            runner = Runner(LaunchSettings(family=choice["family"], model=choice["model"]),
                            catalog=catalog, emit=lambda *_a, **_kw: None)
            shape = runner.model_shape()
            if shape not in usable:
                try:
                    usable[shape] = bool(shape_engine.find(shape, components, full=False)) if shape else ec.status(components).get("usable")
                except ec.EngineMissing:
                    usable[shape] = False
            if usable[shape]:
                compatible.append(path)
        return {"models": installed, "compatible": compatible}

    components = default_components_dir(ec)
    title = None
    if action == "component-update":
        component, version = args
        shape = None
    elif action == "shape-update" and not args[0]:
        shape = args[1]
    else:
        catalog = Catalog(src=root)
        family, variant = args[:2]
        family, variant = catalog.resolve(variant, family)
        runner = Runner(LaunchSettings(family=family, model=variant), catalog=catalog, emit=lambda *_a, **_kw: None)
        shape = runner.model_shape()
        title = runner.model_title()

    source = _feed_source(argparse.Namespace(feed=None), components)
    ctx = updater.Context(components=components, source=source, trusted=signing.load_trusted_keys(),
                          hardware=updater.detect_hardware(), serving=updater.serving_now, emit=emit)
    if action == "shape-check":
        state = updater.State(components)
        sequence = (state.data.get("feed") or {}).get("sequence")
        feed = feedmod.fetch(ctx.source, ctx.trusted, timeout=ctx.feed_timeout, last_sequence=sequence,
                             channel=ctx.channel, now=ctx.now)
        if not shape:
            return {"component": "engine", **updater.decide_engine(feed, ctx, state, want_engine=True)}
        return shape_engine.decide_one(feed, ctx, shape, title=title)
    with updater.update_lock(components):
        state = updater.State(components)
        feed = updater.open_feed(ctx, state)
        if action == "component-update":
            updater.idle_gate(ctx)
            if component == "engine":
                offer = updater.decide_engine(feed, ctx, state, want_engine=True)
                offered = (offer.get("offered") or {}).get("version")
                install = updater.update_engine
            else:
                offer = updater.decide_control(feed, ctx, state)
                offered = offer.get("offered")
                install = updater.update_control
            if offered != version or offer["status"] not in ("available", "install"):
                raise ValueError("La versione offerta è cambiata. Verifica gli aggiornamenti.")
            result = install(ctx, feed, state)
            state.save()
            if not result.get("changed"):
                raise ValueError(result.get("note") or "Strata non ha applicato l’aggiornamento.")
            return result
        offer = shape_engine.decide_one(feed, ctx, shape, title=title)
        if offer["offered"] != args[2]:
            raise ValueError("La versione offerta è cambiata. Verifica gli aggiornamenti.")
        if ctx.serving():
            raise ValueError("Arresta il modello in Strata prima di aggiornare il motore.")
        result = shape_engine.update_one(ctx, feed, shape, title=title)
        state.save()
        return result


if __name__ == "__main__":
    try:
        with redirect_stdout(sys.stderr):
            payload = run(str(Path(sys.argv[1])), sys.argv[2], sys.argv[3:])
        if isinstance(payload, int):
            sys.exit(payload)
        emit({"ok": True, **payload})
    except Exception as exc:
        emit({"ok": False, "error": {"message": str(exc)}})
        sys.exit(1)
