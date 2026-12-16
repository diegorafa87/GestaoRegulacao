(function () {
    function normalizar(texto) {
        return (texto || '')
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .toLowerCase()
            .trim();
    }

    function somenteNumeros(texto) {
        return (texto || '').replace(/\D/g, '');
    }

    function inicializar(container) {
        const campoBusca = container.querySelector('#profissional_busca');
        const campoValor = container.querySelector('#profissional_solicitante');
        const lista = container.querySelector('#profissionais-sugestoes');
        const campoOcupacao = document.getElementById(container.dataset.campoOcupacao);
        const opcoes = Array.from(container.querySelectorAll('.profissional-opcao'));
        const mensagemSemResultado = container.querySelector('.profissional-sem-resultado');
        const botoesCadastrar = Array.from(container.querySelectorAll('.btn-cadastrar-profissional'));
        const formularioCadastro = container.querySelector('.profissional-cadastro');
        const campoNomeNovo = container.querySelector('#novo_profissional_nome');
        const campoOcupacaoNovo = container.querySelector('#novo_profissional_ocupacao');
        const campoConselhoNovo = container.querySelector('#novo_profissional_conselho');
        const campoRegistroNovo = container.querySelector('#novo_profissional_registro');
        const feedbackRegistroNovo = container.querySelector('#novo_profissional_registro_feedback');
        const botaoSalvar = container.querySelector('.btn-salvar-profissional');
        const botaoCancelar = container.querySelector('.btn-cancelar-profissional');
        const mensagemCadastro = container.querySelector('.profissional-cadastro-mensagem');
        let opcaoDestacada = -1;

        function somenteNumeros(valor) {
            return (valor || '').replace(/\D/g, '');
        }

        function normalizarConselho(valor) {
            return normalizar(valor).replace(/[^a-z0-9]/g, '');
        }

        function validarRegistroDuplicado() {
            const registro = somenteNumeros(campoRegistroNovo.value);
            const conselho = normalizarConselho(campoConselhoNovo.value);
            const existente = registro && opcoes.find((opcao) => (
                somenteNumeros(opcao.dataset.numeroConselho) === registro
                && normalizarConselho(opcao.dataset.conselho) === conselho
            ));

            campoRegistroNovo.classList.toggle('is-invalid', Boolean(existente));
            campoRegistroNovo.setCustomValidity(
                existente
                    ? `Já registrado para ${existente.dataset.valor}.`
                    : ''
            );
            feedbackRegistroNovo.textContent = existente
                ? `Já registrado para ${existente.dataset.valor}.`
                : '';
            return existente;
        }

        function preencherOcupacao(opcao) {
            if (!campoOcupacao) return;
            if (!opcao) {
                campoOcupacao.value = '';
                return;
            }

            const ocupacao = opcao.dataset.ocupacao || '';
            const conselho = opcao.dataset.conselho || '';
            const numeroConselho = opcao.dataset.numeroConselho || '';
            const identificacaoConselho = conselho
                ? `${conselho}${numeroConselho ? `: ${numeroConselho}` : ''}`
                : '';
            campoOcupacao.value = [ocupacao, identificacaoConselho].filter(Boolean).join(' | ');
        }

        function opcoesVisiveis() {
            return opcoes.filter((opcao) => !opcao.classList.contains('d-none'));
        }

        function destacar(indice) {
            const visiveis = opcoesVisiveis();
            opcaoDestacada = Math.max(-1, Math.min(indice, visiveis.length - 1));
            visiveis.forEach((opcao, posicao) => {
                opcao.classList.toggle('active', posicao === opcaoDestacada);
            });
        }

        function filtrar() {
            const termos = normalizar(campoBusca.value).split(/\s+/).filter(Boolean);
            let quantidadeVisivel = 0;

            opcoes.forEach((opcao) => {
                const texto = normalizar(opcao.dataset.busca);
                const numeroRegistro = somenteNumeros(opcao.dataset.numeroConselho);
                const corresponde = termos.every((termo) => (
                    texto.includes(termo)
                    || (somenteNumeros(termo) && numeroRegistro.includes(somenteNumeros(termo)))
                ));
                opcao.classList.toggle('d-none', !corresponde);
                if (corresponde) quantidadeVisivel += 1;
            });

            mensagemSemResultado.style.display = quantidadeVisivel ? 'none' : 'block';
            destacar(-1);
            lista.style.display = 'block';
        }

        function selecionar(opcao) {
            campoBusca.value = opcao.dataset.valor;
            campoValor.value = opcao.dataset.valor;
            preencherOcupacao(opcao);
            lista.style.display = 'none';
            opcaoDestacada = -1;
        }

        function mostrarCadastro() {
            formularioCadastro.classList.remove('d-none');
            campoNomeNovo.value = campoBusca.value.trim();
            campoRegistroNovo.value = '';
            mensagemCadastro.textContent = '';
            mensagemCadastro.className = 'profissional-cadastro-mensagem small';
            validarRegistroDuplicado();
            campoNomeNovo.focus();
        }

        function criarOpcao(profissional) {
            const opcao = document.createElement('button');
            opcao.type = 'button';
            opcao.className = 'list-group-item list-group-item-action profissional-opcao';
            opcao.setAttribute('role', 'option');
            opcao.dataset.valor = profissional.valor;
            opcao.dataset.ocupacao = profissional.ocupacao;
            opcao.dataset.conselho = profissional.conselho_profissional;
            opcao.dataset.numeroConselho = profissional.numero_conselho;
            opcao.dataset.busca = [
                profissional.valor,
                profissional.conselho_profissional,
                profissional.numero_conselho,
            ].join(' ');
            const nome = document.createElement('span');
            nome.className = 'fw-semibold';
            nome.textContent = profissional.valor;
            const registro = document.createElement('small');
            registro.className = 'text-muted d-block';
            registro.textContent = `Já cadastrado • ${profissional.conselho_profissional}: ${profissional.numero_conselho}`;
            opcao.append(nome, registro);
            opcao.addEventListener('mousedown', (evento) => evento.preventDefault());
            opcao.addEventListener('click', () => selecionar(opcao));
            lista.insertBefore(opcao, mensagemSemResultado);
            opcoes.push(opcao);
            return opcao;
        }

        async function salvarProfissional() {
            const dados = {
                nome: campoNomeNovo.value.trim(),
                ocupacao: campoOcupacaoNovo.value.trim(),
                conselho_profissional: campoConselhoNovo.value.trim(),
                numero_conselho: campoRegistroNovo.value.trim(),
            };
            if (validarRegistroDuplicado()) {
                campoRegistroNovo.focus();
                return;
            }
            botaoSalvar.disabled = true;
            mensagemCadastro.textContent = 'Salvando...';
            mensagemCadastro.className = 'profissional-cadastro-mensagem small text-muted';

            try {
                const resposta = await fetch(container.dataset.cadastroUrl, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(dados),
                });
                const resultado = await resposta.json();
                if (!resposta.ok) {
                    mensagemCadastro.textContent = resultado.erro || 'Não foi possível cadastrar o profissional.';
                    mensagemCadastro.className = 'profissional-cadastro-mensagem small text-danger';
                    if (resultado.campo === 'registro' && resultado.profissional) {
                        campoRegistroNovo.classList.add('is-invalid');
                        campoRegistroNovo.setCustomValidity(
                            `Já registrado para ${resultado.profissional.valor}.`
                        );
                        feedbackRegistroNovo.textContent =
                            `Já registrado para ${resultado.profissional.valor}.`;
                        campoRegistroNovo.focus();
                    }
                    return;
                }

                const opcao = criarOpcao(resultado.profissional);
                selecionar(opcao);
                formularioCadastro.classList.add('d-none');
                mensagemCadastro.textContent = '';
            } catch (erro) {
                mensagemCadastro.textContent = 'Não foi possível cadastrar o profissional. Tente novamente.';
                mensagemCadastro.className = 'profissional-cadastro-mensagem small text-danger';
            } finally {
                botaoSalvar.disabled = false;
            }
        }

        campoBusca.addEventListener('focus', filtrar);
        campoBusca.addEventListener('input', () => {
            campoValor.value = '';
            preencherOcupacao(null);
            filtrar();
        });
        campoBusca.addEventListener('keydown', (evento) => {
            const visiveis = opcoesVisiveis();
            if (evento.key === 'ArrowDown') {
                evento.preventDefault();
                destacar(opcaoDestacada + 1);
            } else if (evento.key === 'ArrowUp') {
                evento.preventDefault();
                destacar(opcaoDestacada - 1);
            } else if (evento.key === 'Enter' && opcaoDestacada >= 0) {
                evento.preventDefault();
                selecionar(visiveis[opcaoDestacada]);
            } else if (evento.key === 'Escape') {
                lista.style.display = 'none';
            }
        });

        opcoes.forEach((opcao) => {
            opcao.addEventListener('mousedown', (evento) => evento.preventDefault());
            opcao.addEventListener('click', () => selecionar(opcao));
        });

        botoesCadastrar.forEach((botao) => botao.addEventListener('click', mostrarCadastro));
        botaoCancelar.addEventListener('click', () => formularioCadastro.classList.add('d-none'));
        botaoSalvar.addEventListener('click', salvarProfissional);
        campoRegistroNovo.addEventListener('input', validarRegistroDuplicado);
        campoConselhoNovo.addEventListener('input', validarRegistroDuplicado);

        container.addEventListener('focusout', () => {
            window.setTimeout(() => {
                if (!container.contains(document.activeElement)) {
                    lista.style.display = 'none';
                }
            }, 0);
        });

        const opcaoInicial = opcoes.find((opcao) => opcao.dataset.valor.toUpperCase() === campoValor.value.toUpperCase());
        if (opcaoInicial) preencherOcupacao(opcaoInicial);
    }

    document.addEventListener('DOMContentLoaded', () => {
        document.querySelectorAll('.profissional-autocomplete').forEach(inicializar);
    });
})();
