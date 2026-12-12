from control.graph import parent

def test_every_leaf_reaches_the_root():
    for n in range(1, 65):
        for i in range(n):
            node, steps = (i, i), 0
            while (up := parent(*node, n)) is not None:
                (plo, phi), (slo, shi) = up
                assert slo == node[1] + 1 or shi == node[0] - 1   # siblings are adjacent
                node, steps = (plo, phi), steps + 1
            assert node == (0, n - 1) and steps <= n.bit_length()
