from django.urls import path
from django.contrib.auth import views as auth_views
from django.views.decorators.cache import never_cache
from . import views

urlpatterns = [
    # Core pages
    path('', views.dashboard, name='dashboard'),
    path('ping/', views.ping, name='ping'),
    path('api/notifications/dismiss/', views.dismiss_notification, name='dismiss_notification'),
    path('map/', views.farm_map, name='farm_map'),
    path('map/marker/<str:tree_id>/', views.tree_marker_detail, name='tree_marker_detail'),
    path('detection/', views.disease_detection, name='disease_detection'),
    path('detection/bulk/', views.bulk_upload, name='bulk_upload'),
    path('detection/sw.js', views.service_worker_js, name='service_worker_js'),
    path('detection/analyze/', views.analyze_detection, name='analyze_detection'),
    path('detection/upload-url/', views.request_upload_url, name='request_upload_url'),
    path('detection/save/', views.save_detection, name='save_detection'),
    path('inventory/', views.tree_inventory, name='tree_inventory'),
    path('inventory/<str:tree_id>/', views.tree_details, name='tree_details'),
    path('reports/', views.reports, name='reports'),
    path('reports/export/csv/', views.export_csv, name='export_csv'),
    path('reports/export/excel/', views.export_excel, name='export_excel'),
    path('reports/export/pdf/', views.export_pdf, name='export_pdf'),

    # Interventions
    path('interventions/', views.interventions_log, name='interventions_log'),
    path('interventions/map/', views.interventions_map, name='interventions_map'),
    path('interventions/create/', views.intervention_create, name='intervention_create'),
    path('interventions/trees/', views.intervention_tree_options, name='intervention_tree_options'),

    # Farm management
    path('farms/', views.farm_list, name='farm_list'),
    path('farms/create/', views.farm_create, name='farm_create'),
    path('farms/<str:farm_id>/', views.farm_detail, name='farm_detail'),
    path('farms/<str:farm_id>/update/', views.farm_update, name='farm_update'),
    path('farms/<str:farm_id>/farmers/add/', views.farm_member_add, name='farm_member_add'),
    path('farms/<str:farm_id>/farmers/<int:member_pk>/remove/', views.farm_member_remove, name='farm_member_remove'),

    # Farm selection
    path('select-farm/', views.select_farm, name='select_farm'),
    path('settings/', views.settings_view, name='settings'),
    path('admin-dashboard/', views.admin_dashboard, name='admin_dashboard'),
    path('manage/users/', views.users_roles, name='users_roles'),
    path('manage/users/<int:user_id>/role/', views.user_set_role, name='user_set_role'),

    # Authentication
    path('login/', never_cache(views.ThrottledLoginView.as_view(template_name='login.html')), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('register/', views.register, name='register'),
]
