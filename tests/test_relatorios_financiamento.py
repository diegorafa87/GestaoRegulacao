import app as app_module


class FakeCursor:
    def __init__(self):
        self.queries = []
        self.executions = []
        self.current_query = ''

    def execute(self, query, params=None):
        self.queries.append(query)
        self.executions.append((query, params))
        self.current_query = query

    def fetchall(self):
        return []


class FakeCursorComSolicitacoes(FakeCursor):
    def fetchall(self):
        if 'AS financiamento' in self.current_query:
            return [('CARDIOLOGIA', '2026-09-10', 'ANA EXEMPLO', 'CONSULTA', '')]
        if 'AS paciente_id' in self.current_query:
            return [(
                9001,
                '12345678901',
                'ANA EXEMPLO',
                'CONSULTA',
                'CARDIOLOGIA',
                '2026-09-10',
                'PRESENTE',
                None,
            )]
        return []


class FakeCursorComDadosSexo(FakeCursor):
    def fetchall(self):
        if 'AS sexo' in self.current_query:
            return [
                ('CARDIOLOGIA', '2026-09-10', 'ANA', 'CONSULTA', 'SUS', 'FEMININO'),
                ('CARDIOLOGIA', '2026-09-11', 'BIA', 'CONSULTA', 'SUS', 'FEMININO'),
                ('ORTOPEDIA', '2026-09-12', 'CAIO', 'CONSULTA', 'SUS', 'MASCULINO'),
                ('ORTOPEDIA', '2026-09-13', 'DANI', 'CONSULTA', 'SUS', ''),
            ]
        return []


class FakeCursorComDetalheEspecialidade(FakeCursor):
    def fetchall(self):
        if 'COUNT(*) AS total_registros' in self.current_query:
            return [
                ('ULTRASSONOGRAFIA TRANSVAGINAL', 1),
                ('ULTRASSONOGRAFIA MAMARIA', 2),
            ]
        if 'AS sexo' in self.current_query:
            return [
                ('ULTRASSONOGRAFIA TRANSVAGINAL', '2026-09-10', 'ANA', 'EXAME', 'SUS', 'FEMININO'),
                ('ULTRASSONOGRAFIA MAMARIA', '2026-09-11', 'BIA', 'EXAME', 'SUS', 'FEMININO'),
                ('ULTRASSONOGRAFIA MAMARIA', '2026-09-12', 'CAIO', 'EXAME', 'SUS', 'MASCULINO'),
            ]
        return []


class FakeCursorComTempoEspera(FakeCursor):
    def fetchall(self):
        if 'AVG(DATE(s.data_realizacao)' in self.current_query:
            return [('CONSULTA', 12.5)]
        return []


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()

    def cursor(self):
        return self.fake_cursor

    def close(self):
        pass


class FakeConnectionComSolicitacoes(FakeConnection):
    def __init__(self):
        self.fake_cursor = FakeCursorComSolicitacoes()


class FakeConnectionComDadosSexo(FakeConnection):
    def __init__(self):
        self.fake_cursor = FakeCursorComDadosSexo()


class FakeConnectionComDetalheEspecialidade(FakeConnection):
    def __init__(self):
        self.fake_cursor = FakeCursorComDetalheEspecialidade()


class FakeConnectionComTempoEspera(FakeConnection):
    def __init__(self):
        self.fake_cursor = FakeCursorComTempoEspera()


def _consultar_relatorios(monkeypatch, query_string):
    connection = FakeConnection()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    response = client.get(f'/relatorios?{query_string}')
    assert response.status_code == 200
    return connection.fake_cursor.queries


def test_relatorios_realizados_com_financiamento_nao_inclui_retirados(monkeypatch):
    queries = _consultar_relatorios(monkeypatch, 'situacao=REALIZADOS&financiamento=SUS')

    queries_com_realizacao = [
        query for query in queries
        if 'data_realizacao IS NOT NULL' in query
    ]
    assert queries_com_realizacao
    assert all(
        "UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'" in query
        for query in queries_com_realizacao
    )


def test_relatorios_retirados_continua_exibindo_retirados(monkeypatch):
    queries = _consultar_relatorios(monkeypatch, 'situacao=RETIRADOS&financiamento=SUS')

    query_resumo = next(query for query in queries if 'COUNT(*) AS total_registros' in query)
    assert "UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'" in query_resumo
    assert "UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'" not in query_resumo


def test_relatorios_filtra_especialidade_por_sexo(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    response = client.get('/relatorios?especialidade=Cardiologia&sexo=FEMININO')

    assert response.status_code == 200
    assert b'value="FEMININO" selected' in response.data
    query_resumo, params_resumo = next(
        execution for execution in connection.fake_cursor.executions
        if 'COUNT(*) AS total_registros' in execution[0]
    )
    assert 'LEFT JOIN paciente p ON p.id = s.paciente_id' in query_resumo
    assert "UPPER(COALESCE(p.sexo, '')) = %s" in query_resumo
    assert 'FEMININO' in params_resumo

    query_pacientes, params_pacientes = next(
        execution for execution in connection.fake_cursor.executions
        if 'COUNT(s.id) AS total_solicitacoes' in execution[0]
    )
    assert "UPPER(COALESCE(p.sexo, '')) = %s" in query_pacientes
    assert 'FEMININO' in params_pacientes


def test_filtro_sexo_na_visao_tempo_de_espera_mantem_parametros(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    response = client.get(
        '/relatorios?view=especialidades_maior_espera&especialidade=Cardiologia&sexo=MASCULINO'
    )

    assert response.status_code == 200
    query_espera, params_espera = next(
        execution for execution in connection.fake_cursor.executions
        if 'AVG(DATE(s.data_realizacao)' in execution[0]
    )
    assert "UPPER(COALESCE(p.sexo, '')) = %s" in query_espera
    assert query_espera.count('%s') == len(params_espera)
    assert 'MASCULINO' in params_espera


def test_relatorios_agrupa_exames_por_grupo_no_relatorio(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    response = client.get('/relatorios?grupo_exame=RESSONANCIA')

    assert response.status_code == 200
    assert b'value="RESSONANCIA" selected' in response.data
    query_resumo, params_resumo = next(
        execution for execution in connection.fake_cursor.executions
        if 'COUNT(*) AS total_registros' in execution[0]
    )
    assert "translate(UPPER(COALESCE(s.especialidade, ''))" in query_resumo
    assert '%RESSONANCIA%' in params_resumo

    query_pacientes, params_pacientes = next(
        execution for execution in connection.fake_cursor.executions
        if 'STRING_AGG(' in execution[0]
    )
    assert "translate(UPPER(COALESCE(s.especialidade, ''))" in query_pacientes
    assert '%RESSONANCIA%' in params_pacientes


def test_grafico_relatorios_mostra_percentual_por_sexo(monkeypatch):
    connection = FakeConnectionComDadosSexo()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    response = client.get('/relatorios')
    conteudo = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'Atendimentos por sexo' in conteudo
    assert 'FEMININO' in conteudo and '2 (50.0%)' in conteudo
    assert 'MASCULINO' in conteudo and '1 (25.0%)' in conteudo
    assert 'NAO INFORMADO' in conteudo and '1 (25.0%)' in conteudo


def test_selecionar_especialidade_exibe_tempo_medio_no_grafico(monkeypatch):
    connection = FakeConnectionComTempoEspera()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    response = client.get('/relatorios?especialidade=Cardiologia')
    conteudo = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'Tempo médio de espera (dias)' in conteudo
    assert '12.5 dias' in conteudo
    query_tempo, params_tempo = next(
        execution for execution in connection.fake_cursor.executions
        if 'AVG(DATE(s.data_realizacao)' in execution[0]
    )
    assert '%CARDIOLOGIA%' in params_tempo
    assert query_tempo.count('%s') == len(params_tempo)


def test_principais_especialidades_exibe_percentuais_dos_itens_ao_selecionar(monkeypatch):
    connection = FakeConnectionComDetalheEspecialidade()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    resposta_grafico = client.get('/relatorios')
    assert resposta_grafico.status_code == 200
    assert b'detalhar_especialidade=ULTRASSONOGRAFIA' in resposta_grafico.data

    resposta_detalhe = client.get(
        '/relatorios?detalhar_especialidade=ULTRASSONOGRAFIA'
    )
    conteudo = resposta_detalhe.get_data(as_text=True)

    assert resposta_detalhe.status_code == 200
    assert 'Itens em ULTRASSONOGRAFIAS' in conteudo
    assert 'TRANSVAGINAL' in conteudo and '1 (33.3%)' in conteudo
    assert 'MAMARIA' in conteudo and '2 (66.7%)' in conteudo


def test_grafico_nao_informado_abre_lista_com_acao_de_correcao(monkeypatch):
    connection = FakeConnectionComSolicitacoes()
    monkeypatch.setattr(app_module, 'conectar', lambda: connection)

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1

    resposta_resumo = client.get('/relatorios')
    assert resposta_resumo.status_code == 200
    assert 'view=financiamento_nao_informado' in resposta_resumo.get_data(as_text=True)

    resposta_lista = client.get(
        '/relatorios?view=financiamento_nao_informado&situacao=REALIZADOS'
    )
    conteudo_lista = resposta_lista.get_data(as_text=True)
    assert resposta_lista.status_code == 200
    assert 'ANA EXEMPLO' in conteudo_lista
    assert '/solicitacao/9001/editar?next=' in conteudo_lista
    assert 'Corrigir' in conteudo_lista

    query_lista = next(query for query in connection.fake_cursor.queries if 'AS paciente_id' in query)
    assert "UPPER(COALESCE(s.financiamento, '')) NOT IN ('SUS', 'CONVENIO')" in query_lista
    assert "UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'" in query_lista
