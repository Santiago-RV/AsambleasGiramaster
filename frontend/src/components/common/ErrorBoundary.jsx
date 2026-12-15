import { Component } from 'react';

// Evita la pantalla en blanco: cualquier error de renderizado muestra cómo recuperarse
export default class ErrorBoundary extends Component {
	state = { hasError: false };

	static getDerivedStateFromError() {
		return { hasError: true };
	}

	componentDidCatch(error, info) {
		console.error('Error de renderizado:', error, info.componentStack);
	}

	render() {
		if (!this.state.hasError) return this.props.children;

		return (
			<div className="w-full min-h-screen flex items-center justify-center p-6 bg-gray-50">
				<div className="max-w-md text-center bg-white rounded-2xl shadow-lg p-8">
					<h1 className="text-xl font-bold text-gray-800 mb-2">Algo salió mal</h1>
					<p className="text-gray-600 mb-6">
						La página no se pudo mostrar. Recárguela para continuar; su sesión se mantiene.
					</p>
					<button
						type="button"
						onClick={() => window.location.reload()}
						className="px-5 py-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold"
					>
						Recargar página
					</button>
				</div>
			</div>
		);
	}
}
