from harness_core.core.disposable import DisposerBag, once, run_disposer


async def test_once_只執行一次():
    calls = []
    d = once(lambda: calls.append(1))

    await run_disposer(d)
    await run_disposer(d)

    assert calls == [1]


async def test_run_disposer_處理非同步拆除():
    calls = []

    async def teardown():
        calls.append("async")

    await run_disposer(once(teardown))

    assert calls == ["async"]


async def test_bag_以_lifo_反捲():
    order = []
    bag = DisposerBag()
    bag.add(once(lambda: order.append("先掛的")))
    bag.add(once(lambda: order.append("後掛的")))

    await bag.dispose()

    # 後掛的可能依賴先掛的，所以要倒過來拆
    assert order == ["後掛的", "先掛的"]


async def test_bag_拆除後不可再註冊():
    bag = DisposerBag()
    await bag.dispose()

    try:
        bag.add(once(lambda: None))
    except RuntimeError:
        pass
    else:
        raise AssertionError("應該拒絕已拆除的 bag")


async def test_單一_disposer_失敗被包含():
    order = []
    bag = DisposerBag()
    bag.add(once(lambda: order.append("底層")))

    def boom():
        raise ValueError("拆除失敗")

    bag.add(once(boom))

    await bag.dispose()

    # 失敗被記錄並包含，底層照拆——中途放棄會漏資源
    assert order == ["底層"]


async def test_bag_二次拆除是_noop():
    calls = []
    bag = DisposerBag()
    bag.add(once(lambda: calls.append(1)))

    await bag.dispose()
    await bag.dispose()

    assert calls == [1]
    assert bag.disposed
