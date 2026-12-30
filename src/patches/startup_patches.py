from ok.core.ui_config import resolve_ui_config
from ok.util.process import parse_arguments_to_map

from src.patches.bot_notification_patch import install_bot_notification_patch
from src.patches.i18n_patch import install_i18n_patch
from src.patches.package_update_patch import install_package_update_patch
from src.patches.plugin_repository_patch import install_plugin_repository_patch
from src.patches.task_group_filter_patch import install_task_group_filter_patch
from src.patches.theme_patch import install_theme_patch


def _disable_opencv_opencl() -> None:
    """Avoid OpenCL/UMat + ptxas OOM under 4K WGC (NTE2e-6f6d)."""
    try:
        import cv2

        if hasattr(cv2, "ocl") and hasattr(cv2.ocl, "setUseOpenCL"):
            cv2.ocl.setUseOpenCL(False)
            from ok import Logger

            Logger.get_logger(__name__).info(
                f"OpenCV OpenCL disabled (useOpenCL={cv2.ocl.useOpenCL()})"
            )
    except Exception:
        pass


def install_startup_patches():
    from src.config import config

    _disable_opencv_opencl()
    from src.patches.featureset_stall_patch import install_featureset_stall_patch

    install_featureset_stall_patch()
    install_package_update_patch()
    install_i18n_patch()
    if config.get("debug"):
        run_code_tab = ["src.ui.RunCodeTab", "RunCodeTab"]
        custom_tabs = config.setdefault("custom_tabs", [])
        if run_code_tab not in custom_tabs:
            custom_tabs.append(run_code_tab)

    use_gui = resolve_ui_config(config) is not None and not parse_arguments_to_map()["headless"]
    install_bot_notification_patch(use_gui=use_gui)
    if use_gui:
        install_task_group_filter_patch()
        install_theme_patch()
        if config.get("plugin"):
            install_plugin_repository_patch(config.get("plugin_repositories", ()))
