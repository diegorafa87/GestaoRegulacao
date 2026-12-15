from pathlib import Path


def test_catalogo_pede_confirmacao_ao_excluir_especialidade():
    template = Path('templates/admin_catalogos.html').read_text(encoding='utf-8')

    assert 'data-confirmar-exclusao="Deseja excluir a especialidade {{ item.valor }}?"' in template


def test_catalogo_pede_confirmacao_ao_excluir_profissional():
    template = Path('templates/admin_catalogos.html').read_text(encoding='utf-8')

    assert 'data-confirmar-exclusao="Deseja excluir o profissional {{ item.valor }}?"' in template
    assert "window.confirm(form.dataset.confirmarExclusao)" in template
