# Ubuntu 发送端插件加载凭据

现行候选切换等待新 systemd 启动实例和实际加载的插件摘要。普通插件列表报告名称、manifest 版本、启用状态和注册计数。同一目录的原始文件可能已替换，列表也可能保持一致。Hermes 的目录加载器调用 Python 的 `exec_module`，通常也能采用适用的字节码缓存。它没有保留送入编译器的原字节摘要。 [候选启用门槛](field_ubuntu_activation.py#L297) · [插件列表](../../../../../gateway/session_discovery.py#L38) · [Hermes 加载器](../../../../../hermes_cli/plugins_loader.py#L814)

本机隔离入口对确切的属主私有 `mission-feishu-gateway/__init__.py` 使用专用源加载器。它读取一次源缓冲区，先核对获准 SHA-256，再把同一缓冲区交给 `source_to_code`。正常 Hermes 注册过程完成后才启用观察回执，核对五个 hook 和唯一 Feishu handler factory。回执带方法、随机挑战、原点与 profile 摘要、实际 PID 和启动时刻、启动实例摘要及加载标识。卸载、更换本次注册或启动身份变化后，原观察入口拒绝提供回执。隔离入口要求没有既存网关状态和私有台账。 [本机测量](field_loaded_sender.py)

回归使用确切 `48eefdec` 源文件。测试提前写入同长度、同修改时间的旧字节码。普通加载器使用旧模块，插件列表与候选相同。受控加载器绕开旧字节码并注册确切候选。测试还通过已有 `ctx.register_rpc` 和网关 RPC 的权限检查，验证 `session:read` 拒绝，`session:control` 返回该次挑战的隔离回执。 [复验](test_field_loaded_sender.py) · [现有插件 RPC](../../../../../hermes_cli/plugin_rpc.py#L18) · [权限入口](../../../../../gateway/session_plugin_rpc.py#L37)

真实启动还需单独批准并接通受信启动观察器。在同一真实 Gateway 内，观察器需先于插件加载生效，将固定文件的编译摘要与确切成功注册绑定，并按实际 scope 保管最新注册的凭据。可以用既有插件 RPC 在受信本机控制套接字返回随机挑战，其响应需与独立的 systemd 启动任务、同一 PID 与启动实例、新鲜 Feishu 心跳一起核对。未知加载或回滚时继续保留原状态。隔离回执带 `isolated_source_to_code` 范围，只供本机代码复查。将启动观察器放在独立受权入口，可以保持 Ubuntu 插件和 Mac 常驻候选的原封存字节。 [现行启动任务与回执](field_ubuntu_activation.py#L278)
