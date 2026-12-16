import logging
import traceback

from django.contrib.auth.hashers import check_password
from django.contrib.sessions.backends.db import SessionStore
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken

from chatbot.models.auth_models import BlacklistedToken
from chatbot.models.company_models import Company, Flow
from chatbot.models.geo_models import ProfileAddress
from chatbot.models.profile_models import Profile
from chatbot.serializer.profile_serializer import ProfileSerializer
from chatbot.translate.ai4Bharat.transliterate import call_ai4bharat_transliterate_api
from chatbot.utils.session_auth import find_mitra_profile,get_profile_email
from chatbot.utils.elevate.profile_utils import call_elevate_logout,call_elevate_generate_token
from middleware.user_details import clear_user_profile_cache

logger = logging.getLogger('django')


def generate_session_id(request):
    try:
        session = SessionStore()
        session.create()
        return JsonResponse({'sessionid': session.session_key})
    except Exception as e:
        logger.error(f'generate_session_id failed: {e}', exc_info=True)
        return JsonResponse({'error': 'Failed to create session.'}, status=500)



@api_view(['POST'])
def post_profile(request):
    try:
        data = request.data.copy()

        # Never accept userid from the request body.
        data.pop('userid', None)

        device_id = (data.get('device_id') or '').strip()

        if not device_id or 'company' not in data:
            return Response({
                'status': 'error',
                'message': 'device_id and company are mandatory'
            }, status=400)

        company = Company.objects.get(slug=data.get('company'))
        details = getattr(request, 'user_details', None)

        first_name = data.get('first_name', '')
        target_language = data.get('preferred_route')

        if first_name and target_language:
            first_names = call_ai4bharat_transliterate_api(
                source_language='en',
                target_language=target_language,
                message_body=first_name
            )

            if first_names and isinstance(first_names, dict):
                first_names = first_names.get('content', [])

            if isinstance(first_names, list) and first_names:
                data['first_name'] = first_names[0]

        # Handle latest flow.
        flow_route = data.get('latest_flow')

        if flow_route:
            flow = Flow.objects.values('id').get(
                flow_route=flow_route
            )
            data['latest_flow'] = flow['id']

        # Resolve existing profile.
        profile, error = find_mitra_profile(
            company,
            device_id,
            details
        )

        if error:
            return Response({
                'status': 'error',
                'message': error[1]
            }, status=error[0])

        if profile is not None:
            return Response(ProfileSerializer(profile).data)

        # Generate profile email based on authentication.
        data['email'] = get_profile_email(
            device_id,
            details
        )

        serializer = ProfileSerializer(data=data)

        if not serializer.is_valid():
            return Response({
                'status': 'error',
                'message': 'Invalid data',
                'errors': serializer.errors
            }, status=400)

        save_kwargs = {
            'company': company
        }

        if details is not None:
            save_kwargs['userid'] = details.userId

        try:
            with transaction.atomic():
                serializer.save(**save_kwargs)

        except IntegrityError:
            # Handle concurrent profile creation.
            profile, error = find_mitra_profile(
                company,
                device_id,
                details
            )

            if error:
                return Response({
                    'status': 'error',
                    'message': error[1]
                }, status=error[0])

            if profile is None:
                return Response({
                    'status': 'error',
                    'message': 'Profile could not be saved'
                }, status=409)

            return Response(ProfileSerializer(profile).data)

        return Response(serializer.data)

    except Company.DoesNotExist:
        return Response({
            'status': 'error',
            'message': 'Company does not exist'
        }, status=404)

    except Flow.DoesNotExist:
        return Response({
            'status': 'error',
            'message': 'Flow does not exist'
        }, status=404)

    except Exception:
        logger.exception("Profile creation failed")

        return Response({
            'status': 'error',
            'message': 'Profile creation failed'
        }, status=500)


@api_view(['POST'])
def login(request):
    try:
        if 'email' in request.data and 'password' in request.data:
            email = request.data['email']
            password = request.data['password']

            p = Profile.objects.filter(email=email)
            if len(p) > 0:
                p = p[0]
                if check_password(password, p.password):
                    profile_address = ProfileAddress.objects.filter(profile=p)
                    if len(profile_address) > 0:
                        state = profile_address[0].state
                    else:
                        state = ''
                    token = RefreshToken.for_user(p)
                    access_token = str(token.access_token)
                    request.session['is_authenticated'] = True
                    request.session['profileid'] = p.id
                    return Response({
                        'status': 'ok',
                        'id': p.id,
                        'first_name': p.first_name,
                        'email': p.email,
                        'access_token': access_token,
                        'company': p.company.slug,
                        'state': state
                    }, status=200)
                logger.error('Password incorrect')
                return Response({
                    'status': 'error',
                    'message': 'Password is incorrect'
                }, status=401)

            logger.error('Profile does not exist')
            return Response({
                'status': 'error',
                'message': 'Profile does not exist'
            }, status=400)

        logger.error('Email and Password are mandatory')
        return Response({
            'status': 'error',
            'message': 'Email and Password are mandatory'
        }, status=400)
    except Exception as e:
        traceback.print_exc()
        return Response({
            'status': 'error',
            'message': str(e)
        }, status=500)


@api_view(['POST'])
def logout(request):
    try:
        access_token = request.headers.get('X-auth-token')
        refresh_token = request.headers.get('X-auth-token')

        if not access_token:
            return Response({
                'status': 'error',
                'message': 'X-auth-token is required'
            }, status=400)
        details = getattr(request, 'user_details', None)
        user_id = details.userId if details else None

        ok, error = call_elevate_logout(
            access_token,
            refresh_token
        )

        if not ok:
            return Response({
                'status': 'error',
                'message': error
            }, status=502)

        # Clear the local Django session if this endpoint
        # owns a Django session.
        # request.session.flush()
         # Clear cached user profile after successful logout.
        if user_id:
            clear_user_profile_cache(user_id)

        return Response({
            'status': 'ok',
            'message': 'Logout successful'
        }, status=200)

    except Exception:
        logger.exception("Logout failed")
        return Response({
            'status': 'error',
            'message': 'Logout failed'
        }, status=500)

@api_view(['POST'])
def generate_access_token(request):
    data = request.data

    # A JSON array or other non-object body has no refresh_token field.
    if not isinstance(data, dict):
        return Response({
            'status': 'error',
            'message': 'Request body must be an object'
        }, status=400)

    refresh_token = data.get('refresh_token')

    if not isinstance(refresh_token, str):
        return Response({
            'status': 'error',
            'message': 'refresh_token must be a string'
        }, status=400)

    refresh_token = refresh_token.strip()
    if not refresh_token:
        return Response({
            'status': 'error',
            'message': 'refresh_token is required'
        }, status=400)

    access_token, error = call_elevate_generate_token(refresh_token)
    if error:
        status_code, message = error
        return Response({'status': 'error', 'message': message}, status=status_code)

    return Response({
        'responseCode': 'OK',
        'result': {'access_token': access_token},
    }, status=200)