from flask import Blueprint, render_template
from dashboard_service import build_dashboard_data

dashboard_bp = Blueprint('dashboard', __name__)

@dashboard_bp.route('/')
def index():
    return render_template('dashboard.html', **build_dashboard_data())
